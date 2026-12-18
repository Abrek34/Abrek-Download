"""İndirme motoru geliştirmeleri: adaptif bağlantı, jitter, limit, birleştirme."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ["ABREK_LANG"] = "tr"

from core.direct import (
    DirectDownloader,
    SharedRateLimiter,
    adaptive_connection_count,
    retry_wait_seconds,
)
from core.errors import TransientDownloadError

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
        downloader.segments = [
            {"start": index, "end": index} for index in range(len(part_payloads))
        ]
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


if __name__ == "__main__":
    unittest.main()
