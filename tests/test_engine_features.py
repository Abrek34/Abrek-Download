"""İndirme motoru geliştirmeleri: adaptif bağlantı, jitter, limit, birleştirme."""

from __future__ import annotations

import base64
import hashlib
import http.client
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

import urllib3.exceptions as ue
from requests import Request

from core.direct import (
    DirectDownloader,
    SharedRateLimiter,
    adaptive_connection_count,
    retry_wait_seconds,
)
from core.errors import (
    DownloadError,
    PermanentDownloadError,
    TransientDownloadError,
)
from core.utils import is_transient_error

MIB = 1024 * 1024


class AdaptiveConnectionTests(unittest.TestCase):
    def test_small_files_are_not_split(self):
        self.assertEqual(adaptive_connection_count(0, 8), 1)
        self.assertEqual(adaptive_connection_count(MIB - 1, 8), 1)

    def test_connection_count_respects_size_and_cap(self):
        self.assertEqual(adaptive_connection_count(MIB, 8), 1)
        self.assertEqual(adaptive_connection_count(4 * MIB, 4), 4)
        self.assertEqual(adaptive_connection_count(64 * MIB, 32), 16)
        self.assertEqual(adaptive_connection_count(64 * MIB, 0), 1)

    def test_high_latency_increases_parallelism_when_size_allows(self):
        normal = adaptive_connection_count(8 * MIB, 8, latency_s=0.05)
        slow = adaptive_connection_count(8 * MIB, 8, latency_s=0.8)
        self.assertEqual(normal, 8)
        self.assertEqual(slow, 8)
        self.assertEqual(adaptive_connection_count(2 * MIB, 8, latency_s=0.8), 2)
        self.assertEqual(adaptive_connection_count(2 * MIB, 8, speed_bps=50_000, latency_s=0.05), 1)

    def test_low_observed_speed_halves_connections(self):
        count = adaptive_connection_count(8 * MIB, 4, latency_s=0.05, speed_bps=100_000)
        self.assertEqual(count, 2)

    def test_invalid_inputs_are_tolerated(self):
        self.assertEqual(adaptive_connection_count(-5, -3, latency_s="x", speed_bps=None), 1)


class AdaptiveChunkTests(unittest.TestCase):
    def test_chunk_size_is_reevaluated_during_stream(self):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader._speed = 0.5 * MIB
        requested: list[int] = []
        payloads = [b"a", b"b", b"c", b""]

        class Raw:
            def read(self, amount, decode_content=False):
                requested.append(amount)
                if len(requested) == 1:
                    downloader._speed = 2 * MIB
                elif len(requested) == 2:
                    downloader._speed = 6 * MIB
                return payloads[len(requested) - 1]

        response = SimpleNamespace(raw=Raw())
        chunks = list(downloader._iter_content(response))
        self.assertEqual(chunks, [b"a", b"b", b"c"])
        self.assertEqual(requested, [128 * 1024, 256 * 1024, 512 * 1024, 512 * 1024])

    def test_falls_back_to_iter_content_for_plain_response_objects(self):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader._speed = 2 * MIB
        sizes: list[int] = []

        class Response:
            raw = None

            def iter_content(self, chunk_size=0):
                sizes.append(chunk_size)
                yield b"govde"

        chunks = list(downloader._iter_content(Response()))
        self.assertEqual(chunks, [b"govde"])
        self.assertEqual(sizes, [256 * 1024])

    def test_raw_read_without_decode_keyword_is_supported(self):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader._speed = 6 * MIB
        requested: list[int] = []

        class Raw:
            def read(self, amount):
                requested.append(amount)
                return b"" if len(requested) > 1 else b"x"

        chunks = list(downloader._iter_content(SimpleNamespace(raw=Raw())))
        self.assertEqual(chunks, [b"x"])
        self.assertEqual(requested, [512 * 1024, 512 * 1024])


class RetryWaitTests(unittest.TestCase):
    def test_exponential_with_deterministic_jitter(self):
        rng = lambda _a, _b: 1.0
        self.assertEqual(retry_wait_seconds(0, rng=rng), 1.0)
        self.assertEqual(retry_wait_seconds(1, rng=rng), 2.0)
        self.assertEqual(retry_wait_seconds(2, rng=rng), 4.0)
        self.assertEqual(retry_wait_seconds(3, rng=rng), 8.0)

    def test_retry_after_overrides_base_but_is_capped(self):
        rng = lambda _a, _b: 1.0
        self.assertEqual(retry_wait_seconds(1, retry_after=15, rng=rng), 15.0)
        self.assertEqual(retry_wait_seconds(1, retry_after=999, cap=60, rng=rng), 60.0)
        self.assertEqual(retry_wait_seconds(1, retry_after=-5, rng=rng), 2.0)
        self.assertEqual(retry_wait_seconds(50, rng=rng), 60.0)


class SharedRateLimiterTests(unittest.TestCase):
    def test_attach_and_detach_track_active_downloads(self):
        limiter = SharedRateLimiter(0)
        limiter.attach(500)
        self.assertEqual(limiter.active, 1)
        self.assertEqual(limiter.total_kbps, 500)
        limiter.attach()
        limiter.attach()
        self.assertEqual(limiter.active, 3)
        limiter.detach()
        limiter.detach()
        limiter.detach()
        limiter.detach()
        self.assertEqual(limiter.active, 0)

    def test_no_limit_returns_immediately(self):
        limiter = SharedRateLimiter(0)
        limiter.attach(0)
        started = time.monotonic()
        limiter.consume(1024 * 1024, lambda: False)
        self.assertLess(time.monotonic() - started, 0.05)

    def test_limited_consume_throttles_and_stops_on_cancel(self):
        limiter = SharedRateLimiter(100)  # 100 KB/s
        limiter.attach(100)
        started = time.monotonic()
        limiter.consume(1024, lambda: False)  # ~10 ms
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.005)
        self.assertLess(elapsed, 0.5)
        cancelled_at = time.monotonic()
        limiter.consume(1024 * 1024, lambda: True)
        self.assertLess(time.monotonic() - cancelled_at, 0.05)

    def test_active_downloads_split_total_limit(self):
        limiter = SharedRateLimiter(100)
        limiter.attach(100)
        limiter.attach(100)
        limiter.consume(100, lambda: True)  # 100 KB/s / 2 = 50 KB/s, iptal edildi
        self.assertEqual(limiter.active, 2)


class MergeIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.out_dir = self.root / "out"
        self.out_dir.mkdir()
        self.part_dir = self.root / "parts"
        self.part_dir.mkdir()

    def make_downloader(self, total: int, part_payloads: list[bytes], verify=False):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader.task = SimpleNamespace(id="task-merge")
        downloader.filename = "video.bin"
        downloader.total = total
        downloader.content_md5 = ""
        offset = 0
        downloader.segments = []
        for payload in part_payloads:
            length = len(payload)
            downloader.segments.append({"start": offset, "end": offset + length - 1})
            offset += length
        downloader.part_dir = self.part_dir
        for index, payload in enumerate(part_payloads):
            (self.part_dir / f"part_{index}").write_bytes(payload)
        config = {"verify_integrity": verify}
        downloader.config = SimpleNamespace(get=lambda key, default=None: config.get(key, default))
        downloader.status_cb = lambda *_args: None
        downloader.log_cb = lambda *_args: None
        downloader._output_dir = lambda: self.out_dir
        downloader._same_device = lambda *_args: True
        downloader._ensure_space = lambda *_args: None
        downloader.should_stop = lambda: False
        return downloader

    def test_merge_concatenates_parts_and_writes_checksum(self):
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=True)
        result = Path(downloader._merge_parts())
        self.assertEqual(result.read_bytes(), b"abcdefgh")
        self.assertTrue((self.out_dir / "video.bin.sha256").is_file())
        self.assertFalse(self.part_dir.exists())

    def test_size_mismatch_leaves_no_corrupt_target_and_keeps_parts(self):
        downloader = self.make_downloader(10, [b"abcd", b"efgh"], verify=False)
        with self.assertRaises(TransientDownloadError) as context:
            downloader._merge_parts()
        self.assertEqual(getattr(context.exception, "code", ""), "size_mismatch")
        leftovers = list(self.out_dir.iterdir())
        self.assertEqual(leftovers, [])
        self.assertTrue((self.part_dir / "part_0").exists())
        self.assertTrue((self.part_dir / "part_1").exists())

    def test_size_mismatch_removes_stale_sidecar(self):
        stale = self.out_dir / "video.bin.sha256"
        stale.write_text("eski", encoding="utf-8")
        downloader = self.make_downloader(10, [b"abcd", b"efgh"], verify=False)
        with self.assertRaises(TransientDownloadError):
            downloader._merge_parts()
        self.assertFalse((self.out_dir / "video.bin").exists())
        self.assertFalse(stale.exists())



    def test_merge_verifies_content_md5_success(self):
        payload = b"abcdefgh"
        digest = hashlib.md5(payload, usedforsecurity=False).digest()
        downloader = self.make_downloader(len(payload), [b"abcd", b"efgh"], verify=True)
        downloader.content_md5 = base64.b64encode(digest).decode("ascii")
        result = Path(downloader._merge_parts())
        self.assertEqual(result.read_bytes(), payload)
        self.assertTrue((self.out_dir / "video.bin.sha256").is_file())
        self.assertFalse(self.part_dir.exists())

    def test_merge_verifies_content_md5_mismatch_cleans_up(self):
        stale = self.out_dir / "video.bin.sha256"
        stale.write_text("eski", encoding="utf-8")
        digest = hashlib.md5(b"baska-veri", usedforsecurity=False).digest()
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=False)
        downloader.content_md5 = base64.b64encode(digest).decode("ascii")
        with self.assertRaises(TransientDownloadError) as context:
            downloader._merge_parts()
        self.assertEqual(getattr(context.exception, "code", ""), "checksum_mismatch")
        self.assertEqual(list(self.out_dir.iterdir()), [])
        self.assertFalse(self.part_dir.exists())

    def test_invalid_content_md5_header_is_ignored_without_weakening_integrity(self):
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=True)
        downloader.content_md5 = "gecersiz-md5"
        self.assertIsNone(downloader._expected_content_md5())
        result = Path(downloader._merge_parts())
        self.assertEqual(result.read_bytes(), b"abcdefgh")

    def test_expected_content_md5_decodes_valid_value(self):
        digest = hashlib.md5(b"abcdefgh", usedforsecurity=False).digest()
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=False)
        downloader.content_md5 = base64.b64encode(digest).decode("ascii")
        self.assertEqual(downloader._expected_content_md5(), digest)
        downloader.content_md5 = base64.b64encode(b"kisa").decode("ascii")
        self.assertIsNone(downloader._expected_content_md5())

    def test_verify_part_sizes_rejects_missing_and_oversized_parts(self):
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=False)
        downloader._verify_part_sizes()

        (self.part_dir / "part_0").write_bytes(b"abc")
        with self.assertRaises(TransientDownloadError) as context:
            downloader._verify_part_sizes()
        self.assertEqual(getattr(context.exception, "code", ""), "incomplete_part")

        (self.part_dir / "part_0").write_bytes(b"abcde")
        with self.assertRaises(TransientDownloadError) as context:
            downloader._verify_part_sizes()
        self.assertEqual(getattr(context.exception, "code", ""), "incomplete_part")

    def test_merge_rejects_oversized_part_before_writing_output(self):
        downloader = self.make_downloader(8, [b"abcd", b"efgh"], verify=False)
        (self.part_dir / "part_1").write_bytes(b"efghi")
        with self.assertRaises(TransientDownloadError) as context:
            downloader._merge_parts()
        self.assertEqual(getattr(context.exception, "code", ""), "incomplete_part")
        self.assertEqual(list(self.out_dir.iterdir()), [])


class StreamErrorMappingTests(unittest.TestCase):
    def _downloader(self):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader._speed = 0.0
        return downloader

    def test_raw_read_transport_errors_become_typed_download_errors(self):
        cases = [
            (ue.ReadTimeoutError(None, "/video.mp4", "timed out"), False, "timeout"),
            (ue.ProtocolError("protocol error"), False, "incomplete"),
            (ue.IncompleteRead(2, 5), False, "incomplete"),
            (ue.DecodeError("bad encoding"), False, "incomplete"),
            (ue.SSLError("certificate verify failed"), True, "ssl"),
        ]
        for error, permanent, code in cases:
            with self.subTest(error=type(error).__name__):
                class Raw:
                    def read(self, amount, decode_content=False):
                        raise error

                with self.assertRaises(DownloadError) as raised:
                    list(
                        self._downloader()._iter_content(
                            SimpleNamespace(raw=Raw())
                        )
                    )
                self.assertIsInstance(
                    raised.exception,
                    PermanentDownloadError if permanent else TransientDownloadError,
                )
                self.assertEqual(raised.exception.code, code)

    def test_plain_iter_content_fallback_converts_transport_errors(self):
        class Response:
            raw = None

            def iter_content(self, chunk_size=0):
                raise ue.ProtocolError("connection reset")

        with self.assertRaises(TransientDownloadError) as raised:
            list(self._downloader()._iter_content(Response()))
        self.assertEqual(raised.exception.code, "incomplete")

        class HttpErrorResponse:
            raw = None

            def iter_content(self, chunk_size=0):
                raise http.client.IncompleteRead(b"ab", 5)

        with self.assertRaises(TransientDownloadError) as raised:
            list(self._downloader()._iter_content(HttpErrorResponse()))
        self.assertEqual(raised.exception.code, "connection")


class HeaderValidationTests(unittest.TestCase):
    def _downloader(self):
        downloader = DirectDownloader.__new__(DirectDownloader)
        downloader.total = 10
        downloader.etag = '"etag-1"'
        return downloader

    def test_partial_headers_accept_matching_range_and_etag(self):
        downloader = self._downloader()
        downloader._validate_partial_headers(
            {"Content-Length": "10", "ETag": '"etag-1"'}, 10
        )

    def test_partial_headers_reject_length_and_etag_mismatch(self):
        downloader = self._downloader()
        with self.assertRaises(PermanentDownloadError) as raised:
            downloader._validate_partial_headers({"Content-Length": "9"}, 10)
        self.assertEqual(raised.exception.code, "invalid_content_length")

        with self.assertRaises(TransientDownloadError) as raised:
            downloader._validate_partial_headers(
                {"Content-Length": "10", "ETag": '"etag-2"'}, 10
            )
        self.assertEqual(raised.exception.code, "content_changed")

    def test_full_headers_validate_content_length(self):
        downloader = self._downloader()
        downloader._validate_full_headers({"Content-Length": "10"})
        downloader._validate_full_headers({})
        with self.assertRaises(TransientDownloadError) as raised:
            downloader._validate_full_headers({"Content-Length": "12"})
        self.assertEqual(raised.exception.code, "content_length_mismatch")


class ResumableResponse:
    def __init__(self, url, status_code, headers, chunks=(), error=None):
        self.url = url
        self.status_code = status_code
        self.headers = headers
        self.raw = self._Raw(list(chunks), error)
        self.closed = False

    class _Raw:
        def __init__(self, chunks, error):
            self.chunks = chunks
            self.error = error

        def read(self, amount, decode_content=False):
            if self.chunks:
                return self.chunks.pop(0)
            if self.error is not None:
                raise self.error
            return b""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True
        return False

    def close(self):
        self.closed = True


class WorkerAndSingleErrorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        values = {
            "allow_local_network": True,
            "speed_limit_kbps": 0,
            "verify_integrity": False,
            "ssl_verify": False,
        }
        config = SimpleNamespace(
            download_dir=self.root / "downloads",
            get=lambda key, default=None: values.get(key, default),
        )
        task = SimpleNamespace(
            id="stream-test",
            url="https://cdn.test/video.mp4",
            title="video",
            referer="",
        )
        with mock.patch("core.direct.PARTS_DIR", self.root / "parts"):
            self.downloader = DirectDownloader(
                task,
                config,
                lambda *_args: None,
                lambda *_args: None,
                lambda *_args: None,
            )
        self.downloader.total = 10
        self.downloader.ranges_supported = True
        self.downloader.etag = '"etag-1"'
        self.downloader.filename = "video.mp4"
        self.downloader.final_url = task.url
        self.downloader._new_session = lambda: SimpleNamespace(close=lambda: None)
        self.downloader._wait_before_retry = lambda *_args: None

    def _partial_headers(self):
        return {
            "Content-Length": "10",
            "Content-Range": "bytes 0-9/10",
            "ETag": '"etag-1"',
        }

    def test_worker_turns_timeout_into_typed_retryable_error(self):
        segment = {"start": 0, "end": 9}
        response = ResumableResponse(
            self.downloader.final_url,
            206,
            self._partial_headers(),
            error=ue.ReadTimeoutError(None, "/video.mp4", "timed out"),
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ), mock.patch("core.direct.MAX_PART_RETRIES", 0):
            self.downloader._worker(0, segment)
        error = self.downloader._get_error()
        self.assertIsNotNone(error)
        self.assertEqual(error.code, "timeout")
        self.assertTrue(is_transient_error(error))

    def test_worker_does_not_retry_ssl_error(self):
        segment = {"start": 0, "end": 9}
        response = ResumableResponse(
            self.downloader.final_url,
            206,
            self._partial_headers(),
            error=ue.SSLError("certificate verify failed"),
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ), mock.patch("core.direct.MAX_PART_RETRIES", 4):
            self.downloader._worker(0, segment)
        error = self.downloader._get_error()
        self.assertIsNotNone(error)
        self.assertEqual(error.code, "ssl")
        self.assertFalse(is_transient_error(error))

    def test_run_single_rejects_200_content_length_mismatch(self):
        response = ResumableResponse(
            self.downloader.final_url,
            200,
            {"Content-Length": "12"},
            chunks=[b"data"],
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ), mock.patch("core.direct.MAX_PART_RETRIES", 0):
            with self.assertRaises(DownloadError) as raised:
                self.downloader._run_single()
        self.assertEqual(raised.exception.code, "content_length_mismatch")
        self.assertTrue(is_transient_error(raised.exception))
        self.assertFalse(self.downloader._part_path(0).exists())

    def test_run_single_rejects_206_content_length_mismatch(self):
        headers = self._partial_headers()
        headers["Content-Length"] = "9"
        response = ResumableResponse(
            self.downloader.final_url, 206, headers, chunks=[b"123456789"]
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ):
            with self.assertRaises(DownloadError) as raised:
                self.downloader._run_single()
        self.assertEqual(raised.exception.code, "invalid_content_length")
        self.assertFalse(is_transient_error(raised.exception))
        self.assertFalse(self.downloader._part_path(0).exists())

    def test_run_single_rejects_206_etag_mismatch(self):
        headers = self._partial_headers()
        headers["ETag"] = '"etag-2"'
        response = ResumableResponse(
            self.downloader.final_url, 206, headers, chunks=[b"0123456789"]
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ), mock.patch("core.direct.MAX_PART_RETRIES", 0):
            with self.assertRaises(DownloadError) as raised:
                self.downloader._run_single()
        self.assertEqual(raised.exception.code, "content_changed")
        self.assertTrue(is_transient_error(raised.exception))

    def test_new_session_enforces_host_only_cookies(self):
        cookie_file = self.root / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            "cdn.example.com\tFALSE\t/\tFALSE\t0\thostonly\tHOST\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tshared\tSHARED\n",
            encoding="utf-8",
        )
        values = {
            "allow_local_network": False,
            "speed_limit_kbps": 0,
            "ssl_verify": True,
            "cookies_file": str(cookie_file),
        }
        config = SimpleNamespace(
            download_dir=self.root / "downloads",
            get=lambda key, default=None: values.get(key, default),
        )
        task = SimpleNamespace(
            id="cookie-test",
            url="https://cdn.example.com/video.mp4",
            title="video",
            referer="",
        )
        with mock.patch("core.direct.PARTS_DIR", self.root / "parts"):
            downloader = DirectDownloader(
                task,
                config,
                lambda *_args: None,
                lambda *_args: None,
                lambda *_args: None,
            )
        try:
            session = downloader.session
            exact = session.prepare_request(
                Request("GET", "https://cdn.example.com/video.mp4")
            )
            self.assertIn("hostonly=HOST", exact.headers.get("Cookie", ""))
            self.assertIn("shared=SHARED", exact.headers.get("Cookie", ""))
            sub = session.prepare_request(
                Request("GET", "https://sub.cdn.example.com/video.mp4")
            )
            self.assertNotIn("hostonly", sub.headers.get("Cookie", ""))
            self.assertIn("shared=SHARED", sub.headers.get("Cookie", ""))
        finally:
            downloader.session.close()


if __name__ == "__main__":
    unittest.main()
