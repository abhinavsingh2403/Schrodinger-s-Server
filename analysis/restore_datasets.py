"""Automated resumable dataset restoration and cryptographic/stream verification.

Restores ONLY:
  1. `data/session_aggregation.jsonl.gz` (1,328,104,319 bytes, MD5 verified)
  2. Three daily archives (`2025-07-07.json.gz`, `2025-08-03.json.gz`,
     `2025-08-09.json.gz`) extracted selectively via Zip64 HTTP Range requests
     from Zenodo `data_all.zip` without downloading the full 19.4 GB ZIP.

Verifies sizes, MD5, CRC32, SHA-256, incremental gzip decompression, and JSONL
streaming without loading large datasets into memory or altering historical
manifests or trained models.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analysis import s3_event_sample as zip_archive
from analysis.verify_download import compute_md5

SESSION_AGG_URL = "https://zenodo.org/api/records/21260400/files/session_aggregation.jsonl.gz/content"
SESSION_AGG_EXPECTED_SIZE = 1_328_104_319
SESSION_AGG_EXPECTED_MD5 = "1f3897650fb420c97c14ff452398c3f8"

USER_AGENT = "Schrodinger-Server-Research/1.0"
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB streaming I/O chunks
RANGE_CHUNK_SIZE = 32 * 1024 * 1024  # 32 MiB HTTP Range requests (stays well below Zenodo rate limit)
DEFAULT_MANIFEST = PROJECT_ROOT / "results" / "exp0" / "event_prefix_study.json"


def _bounded_range_checked(url: str, start: int, end: int, retries: int = 5) -> bytes:
    """Fetch exact `[start, end]` byte range with strict `206` and `Content-Range` checks."""
    expected_len = end - start + 1
    if expected_len <= 0:
        raise ValueError(f"Invalid byte range [{start}, {end}]")

    last_err: Optional[Exception] = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            headers={
                "Range": f"bytes={start}-{end}",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.status != 206:
                    raise ValueError(
                        f"Expected HTTP 206 Partial Content for range {start}-{end}, got {resp.status}"
                    )
                content_range = resp.headers.get("Content-Range", "")
                expected_prefix = f"bytes {start}-{end}/"
                if not content_range.startswith(expected_prefix):
                    raise ValueError(
                        f"Unexpected Content-Range header: {content_range!r} (expected prefix {expected_prefix!r})"
                    )
                chunks: List[bytes] = []
                total_read = 0
                while total_read < expected_len:
                    buf = resp.read(min(CHUNK_SIZE, expected_len - total_read))
                    if not buf:
                        break
                    chunks.append(buf)
                    total_read += len(buf)
                body = b"".join(chunks)
                if len(body) != expected_len:
                    raise ValueError(
                        f"Truncated HTTP Range response at {start}-{end}: got {len(body)} of {expected_len} bytes"
                    )
                return body
        except urllib.error.HTTPError as exc:
            last_err = exc
            if attempt + 1 < retries:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait_s = float(retry_after) + 1.0 if (exc.code == 429 and retry_after and retry_after.isdigit()) else min(30.0, 2.0 * (attempt + 1))
                print(
                    f"  HTTP {exc.code} retry {attempt + 1}/{retries - 1} for {start}-{end} (sleep {wait_s:.1f}s)",
                    flush=True,
                )
                time.sleep(wait_s)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            last_err = exc
            if attempt + 1 < retries:
                wait_s = min(30.0, 1.5 * (attempt + 1))
                print(
                    f"  Range retry {attempt + 1}/{retries - 1} for {start}-{end}: {exc} (sleep {wait_s:.1f}s)",
                    flush=True,
                )
                time.sleep(wait_s)
    raise RuntimeError(f"Failed range request {start}-{end} after {retries} attempts: {last_err}")


def stream_hashes_and_gzip_jsonl_check(
    gz_path: Path,
    *,
    check_jsonl_lines: bool = True,
) -> Dict[str, Any]:
    """Stream-verify CRC32, SHA-256, compressed size, gzip stream EOF, and incremental JSONL."""
    if not gz_path.is_file():
        raise FileNotFoundError(f"Missing file to verify: {gz_path}")

    crc = 0
    sha = hashlib.sha256()
    compressed_bytes = 0
    with gz_path.open("rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            crc = zlib.crc32(chunk, crc)
            sha.update(chunk)
            compressed_bytes += len(chunk)

    uncompressed_bytes = 0
    line_count = 0
    valid_json_samples = 0
    sample_errors = 0

    # Stream-decompress incrementally via gzip.GzipFile to keep memory usage O(1).
    with gzip.open(gz_path, mode="rb") as gf:
        if check_jsonl_lines:
            carry = b""
            while chunk := gf.read(CHUNK_SIZE):
                uncompressed_bytes += len(chunk)
                data = carry + chunk
                lines = data.split(b"\n")
                carry = lines.pop()
                for raw_line in lines:
                    line_count += 1
                    if line_count <= 5 or line_count % 500_000 == 0:
                        try:
                            obj = json.loads(raw_line.decode("utf-8"))
                            if isinstance(obj, dict):
                                valid_json_samples += 1
                            else:
                                sample_errors += 1
                        except Exception:
                            sample_errors += 1
            if carry.strip():
                line_count += 1
                try:
                    obj = json.loads(carry.decode("utf-8"))
                    if isinstance(obj, dict):
                        valid_json_samples += 1
                    else:
                        sample_errors += 1
                except Exception:
                    sample_errors += 1
        else:
            while chunk := gf.read(CHUNK_SIZE):
                uncompressed_bytes += len(chunk)

    if sample_errors > 0 or (check_jsonl_lines and valid_json_samples == 0):
        raise ValueError(
            f"JSONL streaming check failed for {gz_path}: valid_samples={valid_json_samples}, errors={sample_errors}"
        )

    return {
        "file": str(gz_path),
        "compressed_bytes": compressed_bytes,
        "uncompressed_bytes": uncompressed_bytes,
        "crc32": crc,
        "sha256": sha.hexdigest().lower(),
        "jsonl_lines": line_count,
        "valid_json_samples": valid_json_samples,
        "gzip_stream_ok": True,
    }


def restore_session_aggregation(data_dir: Path) -> Dict[str, Any]:
    """Resumably download `data/session_aggregation.jsonl.gz` and verify size, MD5, and gzip JSONL."""
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "session_aggregation.jsonl.gz"
    part = data_dir / "session_aggregation.jsonl.gz.part"

    if target.is_file():
        size = target.stat().st_size
        print(f"Found existing {target} ({size:,} bytes); verifying MD5...", flush=True)
        if size == SESSION_AGG_EXPECTED_SIZE:
            md5 = compute_md5(target, chunk_size=CHUNK_SIZE)
            if md5 == SESSION_AGG_EXPECTED_MD5:
                print(f"Verified existing {target.name}: MD5={md5} MATCH", flush=True)
                stream_info = stream_hashes_and_gzip_jsonl_check(target)
                return {**stream_info, "md5": md5, "expected_md5": SESSION_AGG_EXPECTED_MD5, "md5_match": True, "reused": True}
            raise ValueError(
                f"Existing {target} failed MD5 verification: got {md5}, expected {SESSION_AGG_EXPECTED_MD5}"
            )
        raise ValueError(
            f"Existing {target} has unexpected size {size} (expected {SESSION_AGG_EXPECTED_SIZE})"
        )

    existing_len = part.stat().st_size if part.is_file() else 0
    if existing_len > SESSION_AGG_EXPECTED_SIZE:
        raise ValueError(f"Partial file {part} exceeds expected size ({existing_len} > {SESSION_AGG_EXPECTED_SIZE})")

    print(
        f"Downloading session_aggregation.jsonl.gz ({SESSION_AGG_EXPECTED_SIZE:,} bytes) "
        f"starting at offset {existing_len:,}...",
        flush=True,
    )

    offset = existing_len
    last_report = time.monotonic()
    while offset < SESSION_AGG_EXPECTED_SIZE:
        end = min(SESSION_AGG_EXPECTED_SIZE - 1, offset + RANGE_CHUNK_SIZE - 1)
        chunk = _bounded_range_checked(SESSION_AGG_URL, offset, end)
        with part.open("ab") as fh:
            fh.write(chunk)
        offset += len(chunk)
        now = time.monotonic()
        if now - last_report >= 5.0 or offset == SESSION_AGG_EXPECTED_SIZE:
            pct = 100.0 * offset / SESSION_AGG_EXPECTED_SIZE
            print(
                f"  session_aggregation.jsonl.gz: {offset:,} / {SESSION_AGG_EXPECTED_SIZE:,} bytes ({pct:.1f}%)",
                flush=True,
            )
            last_report = now

    final_size = part.stat().st_size
    if final_size != SESSION_AGG_EXPECTED_SIZE:
        raise ValueError(f"Download size mismatch for {part}: {final_size} != {SESSION_AGG_EXPECTED_SIZE}")

    md5 = compute_md5(part, chunk_size=CHUNK_SIZE)
    if md5 != SESSION_AGG_EXPECTED_MD5:
        raise ValueError(
            f"MD5 mismatch for {part}: computed={md5}, expected={SESSION_AGG_EXPECTED_MD5}. Kept .part for inspection."
        )

    stream_info = stream_hashes_and_gzip_jsonl_check(part)
    part.replace(target)
    stream_info["file"] = str(target)
    print(f"Verified and saved {target.name}: MD5={md5} MATCH, lines={stream_info['jsonl_lines']:,}", flush=True)
    return {**stream_info, "md5": md5, "expected_md5": SESSION_AGG_EXPECTED_MD5, "md5_match": True, "reused": False}


def _verify_existing_prefix_member(path: Path, expected: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Verify existing daily .json.gz member against CRC32, SHA-256, and gzip JSONL."""
    if not path.is_file():
        return None
    info = stream_hashes_and_gzip_jsonl_check(path)
    if info["crc32"] != expected["zip_crc32"] or info["sha256"] != expected["sha256"].lower():
        raise ValueError(
            f"Existing {path} failed manifest verification: "
            f"crc32={info['crc32']} (expected {expected['zip_crc32']}), "
            f"sha256={info['sha256']} (expected {expected['sha256']})"
        )
    if info["jsonl_lines"] != expected["events"]:
        raise ValueError(
            f"Existing {path} event line count {info['jsonl_lines']} != manifest {expected['events']}"
        )
    return {**info, "manifest_match": True, "reused": True}


def restore_event_prefix_members(
    folder: Path,
    manifest_path: Path = DEFAULT_MANIFEST,
) -> Dict[str, Dict[str, Any]]:
    """Selectively extract the 3 event-prefix `.json.gz` days via Zip64 HTTP Range requests."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing event prefix manifest: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_days = manifest.get("days", {})
    if sorted(manifest_days.keys()) != ["2025-07-07", "2025-08-03", "2025-08-09"]:
        raise ValueError(f"Unexpected days in manifest {manifest_path}: {sorted(manifest_days.keys())}")

    folder.mkdir(parents=True, exist_ok=True)
    zip_archive.fetch_range = _bounded_range_checked
    entries = zip_archive.list_zip_entries()

    results: Dict[str, Dict[str, Any]] = {}
    for day, expected in sorted(manifest_days.items()):
        filename = f"{day}.json.gz"
        dest = folder / filename
        reused = _verify_existing_prefix_member(dest, expected)
        if reused is not None:
            print(f"Verified existing {filename}: CRC32 & SHA-256 MATCH", flush=True)
            results[day] = reused
            continue

        entry = next((e for e in entries if Path(e["name"]).name == filename), None)
        if entry is None:
            raise FileNotFoundError(f"ZIP entry {filename} not found in remote data_all.zip central directory")
        if entry["crc32"] != expected["zip_crc32"]:
            raise ValueError(
                f"Remote ZIP entry CRC32 {entry['crc32']} != manifest {expected['zip_crc32']} for {filename}"
            )

        offset = entry["local_header_offset"]
        header = _bounded_range_checked(zip_archive.ZENODO_DATA_ALL_URL, offset, offset + 63)
        if header[:4] != b"PK\x03\x04" or entry["compression_method"] != 8:
            raise ValueError(f"Unsupported or invalid ZIP local header for {filename}")
        name_len, extra_len = struct.unpack("<HH", header[26:30])
        data_start = offset + 30 + name_len + extra_len

        deflate_cache = dest.with_suffix(".deflate.part")
        out_part = dest.with_suffix(".part")

        compressed_total = entry["compressed_size"]
        cached_len = deflate_cache.stat().st_size if deflate_cache.is_file() else 0
        if cached_len > compressed_total:
            raise ValueError(f"Compressed cache {deflate_cache} exceeds entry size ({cached_len} > {compressed_total})")

        print(
            f"Extracting {filename} via HTTP Range (deflate stream {compressed_total:,} bytes, "
            f"resuming at {cached_len:,})...",
            flush=True,
        )

        # Fetch any remaining deflate stream bytes into resumable cache, then stream-inflate to out_part.
        rel = cached_len
        while rel < compressed_total:
            req_len = min(RANGE_CHUNK_SIZE, compressed_total - rel)
            chunk = _bounded_range_checked(
                zip_archive.ZENODO_DATA_ALL_URL, data_start + rel, data_start + rel + req_len - 1
            )
            with deflate_cache.open("ab") as cfh:
                cfh.write(chunk)
            rel += len(chunk)
            pct = 100.0 * rel / compressed_total
            print(f"  {filename} range fetch: {rel:,} / {compressed_total:,} bytes ({pct:.1f}%)", flush=True)

        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        crc = 0
        sha = hashlib.sha256()
        inflated_size = 0
        with deflate_cache.open("rb") as cfh, out_part.open("wb") as ofh:
            while block := cfh.read(CHUNK_SIZE):
                decoded = inflater.decompress(block)
                if decoded:
                    ofh.write(decoded)
                    crc = zlib.crc32(decoded, crc)
                    sha.update(decoded)
                    inflated_size += len(decoded)
            tail = inflater.flush()
            if tail:
                ofh.write(tail)
                crc = zlib.crc32(tail, crc)
                sha.update(tail)
                inflated_size += len(tail)

        if not inflater.eof:
            raise ValueError(f"DEFLATE stream incomplete for {filename}")
        if inflated_size != entry["uncompressed_size"]:
            raise ValueError(
                f"ZIP entry extracted size {inflated_size} != expected {entry['uncompressed_size']} for {filename}"
            )
        if crc != expected["zip_crc32"]:
            raise ValueError(f"CRC32 mismatch for {filename}: {crc} != {expected['zip_crc32']}")
        digest = sha.hexdigest().lower()
        if digest != expected["sha256"].lower():
            raise ValueError(f"SHA-256 mismatch for {filename}: {digest} != {expected['sha256']}")

        stream_info = stream_hashes_and_gzip_jsonl_check(out_part)
        if stream_info["jsonl_lines"] != expected["events"]:
            raise ValueError(
                f"Extracted {filename} line count {stream_info['jsonl_lines']} != manifest {expected['events']}"
            )

        out_part.replace(dest)
        deflate_cache.unlink(missing_ok=True)
        stream_info["file"] = str(dest)
        print(
            f"Verified and saved {filename}: CRC32={crc} SHA256={digest[:16]}... "
            f"MATCH, lines={stream_info['jsonl_lines']:,}",
            flush=True,
        )
        results[day] = {
            **stream_info,
            "zip_compressed_bytes": compressed_total,
            "expected_crc32": expected["zip_crc32"],
            "expected_sha256": expected["sha256"].lower(),
            "expected_events": expected["events"],
            "manifest_match": True,
            "reused": False,
        }

    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "data")
    parser.add_argument("--prefix-dir", type=Path, default=PROJECT_ROOT / "data" / "event_prefix_study")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--skip-agg", action="store_true")
    parser.add_argument("--skip-prefix", action="store_true")
    args = parser.parse_args(argv)

    summary: Dict[str, Any] = {}
    if not args.skip_agg:
        summary["session_aggregation"] = restore_session_aggregation(args.data_dir)
    if not args.skip_prefix:
        summary["event_prefix_study"] = restore_event_prefix_members(args.prefix_dir, args.manifest)

    print(json.dumps(summary, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
