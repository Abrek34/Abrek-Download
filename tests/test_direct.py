"""Doğrudan indirici parça planlama testleri."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests
import urllib3.exceptions as ue

os.environ["ABREK_LANG"] = "tr"

from core.direct import (
    DirectDownloader,
    SharedRateLimiter,
    _parse_content_range,
    plan_segments,
)
from core.errors import (
    AuthenticationError,
    DiskSpaceError,
    DownloadError,
    NotDirectError,
    PermanentDownloadError,
    ResourceNotFoundError,
    TransientDownloadError,
)
from core.netguard import BlockedUrlError
from core.utils import is_transient_error


class PlanSegmentsTests(unittest.TestCase):
    def test_single_segment(self):
        self.assertEqual(plan_segments(100, 1), [{"start": 0, "end": 99}])

    def test_even_split_covers_all_bytes(self):
        segments = plan_segments(100, 4)
        self.assertEqual(
            segments,
            [
                {"start": 0, "end": 24},
                {"start": 25, "end": 49},
                {"start": 50, "end": 74},
                {"start": 75, "end": 99},
            ],
        )
        covered = sum(segment["end"] - segment["start"] + 1 for segment in segments)
        self.assertEqual(covered, 100)
        for previous, current in zip(segments, segments[1:]):
            self.assertEqual(previous["end"] + 1, current["start"])

    def test_uneven_split_still_covers_all_bytes(self):
        segments = plan_segments(10, 3)
        self.assertEqual(segments[0]["start"], 0)
        self.assertEqual(segments[-1]["end"], 9)
        for segment in segments:
            self.assertGreaterEqual(segment["end"], segment["start"])
        covered = sum(segment["end"] - segment["start"] + 1 for segment in segments)
        self.assertEqual(covered, 10)

    def test_more_parts_than_bytes_are_clamped(self):
        segments = plan_segments(3, 10)
        self.assertEqual(len(segments), 3)
        self.assertTrue(all(segment["start"] == segment["end"] for segment in segments))

    def test_zero_and_negative_total(self):
        self.assertEqual(plan_segments(0, 4), [{"start": 0, "end": -1}])
        self.assertEqual(plan_segments(-5, 4), [{"start": 0, "end": -1}])

    def test_zero_parts_falls_back_to_one(self):
        self.assertEqual(plan_segments(50, 0), [{"start": 0, "end": 49}])


class DirectResumeTests(unittest.TestCase):
    def make_downloader(self, directory: str) -> DirectDownloader:
        task = SimpleNamespace(
            id="resume-test",
            url="https://cdn.test/video.mp4",
            title="video",
            referer="",
        )
        config = SimpleNamespace(
            download_dir=Path(directory) / "downloads",
            get=lambda key, default=None: (
                True if key == "allow_local_network" else default
            ),
        )
        return DirectDownloader(
            task,
            config,
            lambda *_args: None,
            lambda *_args: None,
            lambda *_args: None,
        )

    def test_content_range_parser_rejects_missing_or_inconsistent_headers(self):
        self.assertEqual(_parse_content_range("bytes 4-9/10"), (4, 9, 10))
        self.assertIsNone(_parse_content_range(""))
        self.assertIsNone(_parse_content_range("bytes 4-10/10"))

    def test_single_download_rejects_206_without_content_range(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("core.direct.PARTS_DIR", Path(directory) / "parts"):
                downloader = self.make_downloader(directory)
                downloader.total = 4
                downloader.ranges_supported = True
                downloader.filename = "video.mp4"
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.url = "https://cdn.test/video.mp4"
                response.status_code = 206
                response.headers = {"Content-Length": "4"}
                response.iter_content.return_value = [b"data"]
                with mock.patch.object(
                    downloader, "_open_safe", return_value=response
                ):
                    with self.assertRaises(DownloadError) as raised:
                        downloader._run_single()
                self.assertEqual(raised.exception.code, "invalid_content_range")
                self.assertFalse(downloader._part_path(0).exists())
                downloader.session.close()

    def test_probe_records_content_md5_and_persists_it_in_meta(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("core.direct.PARTS_DIR", Path(directory) / "parts"):
                downloader = self.make_downloader(directory)
                digest = hashlib.md5(b"0123456789", usedforsecurity=False).digest()
                response = SimpleNamespace(
                    url="https://cdn.test/video.mp4",
                    status_code=200,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": "10",
                        "Accept-Ranges": "bytes",
                        "ETag": '"etag-1"',
                        "Content-MD5": base64.b64encode(digest).decode("ascii") + "\r\n",
                        "Content-Disposition": 'attachment; filename="video.mp4"',
                    },
                )
                with mock.patch.object(
                    downloader, "_open_safe", return_value=response
                ) as open_safe:
                    downloader.probe()
                self.assertEqual(open_safe.call_args.args[1], "head")
                self.assertEqual(downloader.total, 10)
                self.assertEqual(downloader.etag, '"etag-1"')
                self.assertEqual(
                    downloader.content_md5,
                    base64.b64encode(digest).decode("ascii"),
                )
                self.assertTrue(downloader.ranges_supported)
                downloader._load_or_create_meta()
                meta = json.loads(downloader.meta_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    meta["content_md5"], base64.b64encode(digest).decode("ascii")
                )
                downloader.session.close()

    def test_resume_without_matching_validator_discards_partial_data(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("core.direct.PARTS_DIR", Path(directory) / "parts"):
                downloader = self.make_downloader(directory)
                downloader.part_dir.mkdir(parents=True)
                downloader.total = 4
                downloader.filename = "video.mp4"
                downloader.segments = [{"start": 0, "end": 3}]
                downloader.meta_path.write_text(
                    '{"url":"https://cdn.test/video.mp4","total":4,'
                    '"filename":"video.mp4","etag":"","last_modified":"",'
                    '"segments":[{"start":0,"end":3}]}',
                    encoding="utf-8",
                )
                downloader._part_path(0).write_bytes(b"old")
                downloader._load_or_create_meta()
                self.assertFalse(downloader._part_path(0).exists())
                downloader.session.close()


if __name__ == "__main__":
    unittest.main()


class StreamStub:
    def __init__(self, url, status, headers, chunks=(), error=None):
        self.url = url
        self.status_code = status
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

    def __exit__(self, *_exc):
        self.closed = True
        return False

    def close(self):
        self.closed = True


class DirectTransferTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.out_dir = self.root / "out"
        self.out_dir.mkdir()
        self.parts_dir = self.root / "parts"
        patcher = mock.patch("core.direct.PARTS_DIR", self.parts_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.values = {
            "allow_local_network": True,
            "speed_limit_kbps": 0,
            "verify_integrity": True,
            "ssl_verify": False,
            "connections": 4,
            "cookies_file": "",
        }
        self.task = SimpleNamespace(
            id="transfer-test",
            url="https://cdn.test/video.mp4",
            title="video",
            referer="",
        )
        self.config = SimpleNamespace(
            download_dir=self.out_dir,
            get=lambda key, default=None: self.values.get(key, default),
        )
        self.logs = []
        self.statuses = []
        self.progress = []
        self.downloader = self.new_downloader()

    def new_downloader(self, task=None, config=None):
        return DirectDownloader(
            task or self.task,
            config or self.config,
            lambda *args: self.progress.append(args),
            lambda key, detail: self.statuses.append((key, detail)),
            lambda *args: None,
            log_cb=lambda line: self.logs.append(line),
        )

    def task_with_id(self, task_id: str):
        return SimpleNamespace(
            id=task_id,
            url=self.task.url,
            title="video",
            referer="",
        )

    def test_validate_target_and_open_safe_block_private_without_allow(self):
        values = dict(self.values, allow_local_network=False)
        config = SimpleNamespace(
            download_dir=self.out_dir,
            get=lambda key, default=None: values.get(key, default),
        )
        task = SimpleNamespace(
            id="blocked",
            url="http://127.0.0.1/private.mp4",
            title="video",
            referer="",
        )
        downloader = self.new_downloader(task, config)
        try:
            with self.assertRaises(PermanentDownloadError) as raised:
                downloader._validate_target(task.url)
            self.assertEqual(raised.exception.code, "blocked_url")
            with self.assertRaises(PermanentDownloadError) as raised:
                downloader._open_safe(
                    downloader.session, "get", task.url, timeout=(1, 1)
                )
            self.assertEqual(raised.exception.code, "blocked_url")
        finally:
            downloader.session.close()

    def test_probe_accepts_head_metadata_and_safe_request(self):
        response = StreamStub(
            self.task.url,
            200,
            {
                "Content-Type": "video/mp4",
                "Content-Length": "10",
                "Accept-Ranges": "bytes",
                "ETag": '"e1"',
                "Content-Disposition": 'attachment; filename="video.mp4"',
            },
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ) as open_safe:
            self.downloader.probe()
        self.assertEqual(open_safe.call_args.args[1], "head")
        self.assertEqual(open_safe.call_args.args[2], self.task.url)
        self.assertEqual(self.downloader.total, 10)
        self.assertTrue(self.downloader.ranges_supported)
        self.assertEqual(self.downloader.etag, '"e1"')
        self.assertEqual(self.downloader.filename, "video.mp4")
        self.assertEqual(self.downloader.content_md5, "")
        self.assertTrue(response.closed)
        self.downloader.session.close()

    def test_probe_falls_back_to_range_get_when_head_is_html_or_403(self):
        for head_status, content_type in ((200, "text/html"), (403, "video/mp4")):
            downloader = self.new_downloader()
            head = StreamStub(
                self.task.url,
                head_status,
                {"Content-Type": content_type, "Content-Length": "100"},
            )
            range_get = StreamStub(
                self.task.url,
                206,
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": "1",
                    "Content-Range": "bytes 0-0/10",
                    "Accept-Ranges": "bytes",
                },
            )
            with mock.patch.object(
                downloader, "_open_safe", side_effect=[head, range_get]
            ) as open_safe:
                downloader.probe()
            self.assertEqual(open_safe.call_count, 2)
            self.assertEqual(open_safe.call_args_list[0].args[1], "head")
            second = open_safe.call_args_list[1]
            self.assertEqual(second.args[1], "get")
            self.assertEqual(second.kwargs["headers"]["Range"], "bytes=0-0")
            self.assertTrue(second.kwargs["stream"])
            self.assertTrue(head.closed)
            self.assertEqual(downloader.total, 10)
            self.assertTrue(downloader.ranges_supported)
            downloader.session.close()

    def test_probe_classifies_auth_missing_html_and_retryable_errors(self):
        cases = [
            (401, {}, AuthenticationError),
            (403, {}, AuthenticationError),
            (404, {}, ResourceNotFoundError),
            (200, {"Content-Type": "text/html; charset=utf-8", "Content-Length": "5"}, NotDirectError),
        ]
        for status, extra, expected in cases:
            downloader = self.new_downloader()
            headers = {"Content-Type": "video/mp4", **extra}
            response = StreamStub(self.task.url, status, headers)
            with mock.patch.object(
                downloader, "_request_probe", return_value=response
            ):
                with self.assertRaises(expected):
                    downloader.probe()
            downloader.session.close()

        downloader = self.new_downloader()
        retryable = StreamStub(
            self.task.url, 503, {"Content-Length": "0", "Retry-After": "1"}
        )
        with (
            mock.patch.object(
                downloader, "_request_probe", return_value=retryable
            ) as request_probe,
            mock.patch.object(downloader, "_wait_before_retry"),
        ):
            with self.assertRaises(DownloadError) as raised:
                downloader.probe()
        self.assertTrue(is_transient_error(raised.exception))
        self.assertEqual(request_probe.call_count, 3)
        downloader.session.close()

    def test_probe_rejects_blocked_redirect_target(self):
        values = dict(self.values, allow_local_network=False)
        config = SimpleNamespace(
            download_dir=self.out_dir,
            get=lambda key, default=None: values.get(key, default),
        )
        downloader = self.new_downloader(config=config)
        response = StreamStub(
            "http://127.0.0.1/redirected.mp4",
            200,
            {"Content-Type": "video/mp4", "Content-Length": "5"},
        )
        with mock.patch.object(
            downloader, "_request_probe", return_value=response
        ):
            with self.assertRaises(PermanentDownloadError) as raised:
                downloader.probe()
        self.assertEqual(raised.exception.code, "blocked_url")
        downloader.session.close()

    def test_probe_retries_request_errors_then_succeeds_or_fails(self):
        response = StreamStub(
            self.task.url,
            200,
            {"Content-Type": "video/mp4", "Content-Length": "4"},
        )
        with (
            mock.patch.object(
                self.downloader,
                "_request_probe",
                side_effect=[requests.ConnectionError("reset"), response],
            ) as request_probe,
            mock.patch.object(self.downloader, "_wait_before_retry") as wait,
        ):
            self.downloader.probe()
        self.assertEqual(request_probe.call_count, 2)
        wait.assert_called_once()
        self.assertEqual(self.downloader.total, 4)
        self.assertTrue(any(self.logs))

        failing = self.new_downloader()
        with (
            mock.patch.object(
                failing,
                "_request_probe",
                side_effect=requests.ConnectionError("reset"),
            ) as request_probe,
            mock.patch.object(failing, "_wait_before_retry"),
        ):
            with self.assertRaises(DownloadError) as raised:
                failing.probe()
        self.assertTrue(is_transient_error(raised.exception))
        self.assertEqual(request_probe.call_count, 3)
        failing.session.close()

    def test_load_or_create_meta_reuses_matching_validator_and_resets_bad_parts(self):
        self.downloader.total = 4
        self.downloader.filename = "video.mp4"
        self.downloader.etag = '"e1"'
        self.downloader.ranges_supported = False
        self.downloader.part_dir.mkdir(parents=True, exist_ok=True)
        self.downloader._part_path(0).write_bytes(b"ab")
        self.downloader.meta_path.write_text(
            json.dumps(
                {
                    "url": self.task.url,
                    "final_url": self.task.url,
                    "total": 4,
                    "filename": "video.mp4",
                    "etag": '"e1"',
                    "content_md5": "",
                    "segments": [{"start": 0, "end": 3}],
                }
            ),
            encoding="utf-8",
        )
        self.downloader._load_or_create_meta()
        self.assertEqual(self.downloader._part_path(0).read_bytes(), b"ab")
        self.assertEqual(self.downloader._downloaded, 2)
        self.assertEqual(self.downloader.meta["etag"], '"e1"')

        # Geçersiz meta parçaları siler ve sıfırdan plan oluşturur.
        self.downloader.meta_path.write_text(
            json.dumps(
                {
                    "url": self.task.url,
                    "total": 4,
                    "filename": "video.mp4",
                    "etag": '"e1"',
                    "segments": [{"start": 2, "end": 1}],
                }
            ),
            encoding="utf-8",
        )
        self.downloader._load_or_create_meta()
        self.assertFalse(self.downloader._part_path(0).exists())
        self.assertEqual(self.downloader.segments, [{"start": 0, "end": 3}])
        # Sunucu içeriği (ETag) değiştiyse eski parçalar korunmaz.
        self.downloader._part_path(0).write_bytes(b"ab")
        self.downloader.meta_path.write_text(
            json.dumps(
                {
                    "url": self.task.url,
                    "total": 4,
                    "filename": "video.mp4",
                    "etag": '"farkli"',
                    "segments": [{"start": 0, "end": 3}],
                }
            ),
            encoding="utf-8",
        )
        self.downloader._load_or_create_meta()
        self.assertFalse(self.downloader._part_path(0).exists())
        self.downloader.session.close()

    def test_run_single_success_and_resume_and_200_fallback(self):
        self.downloader.total = 10
        self.downloader.final_url = self.task.url
        self.downloader.filename = "video.mp4"
        response = StreamStub(
            self.task.url,
            200,
            {"Content-Length": "10"},
            chunks=[b"12345", b"67890"],
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ) as open_safe:
            self.downloader._run_single()
        self.assertEqual(self.downloader._part_path(0).read_bytes(), b"1234567890")
        self.assertEqual(open_safe.call_args.args[1], "get")
        self.assertTrue(open_safe.call_args.kwargs["stream"])
        self.assertTrue(response.closed)
        self.assertTrue(self.progress)

        resumed = self.new_downloader(self.task_with_id("resumed"))
        resumed.total = 6
        resumed.etag = '"e1"'
        resumed.ranges_supported = True
        resumed.final_url = self.task.url
        resumed.filename = "video.mp4"
        resumed._part_path(0).parent.mkdir(parents=True, exist_ok=True)
        resumed._part_path(0).write_bytes(b"abc")
        partial = StreamStub(
            self.task.url,
            206,
            {
                "Content-Length": "3",
                "Content-Range": "bytes 3-5/6",
                "ETag": '"e1"',
            },
            chunks=[b"def"],
        )
        with mock.patch.object(
            resumed, "_open_safe", return_value=partial
        ) as open_safe:
            resumed._run_single()
        headers = open_safe.call_args.kwargs["headers"]
        self.assertEqual(headers["Range"], "bytes=3-")
        self.assertEqual(headers["If-Range"], '"e1"')
        self.assertEqual(resumed._part_path(0).read_bytes(), b"abcdef")
        resumed.session.close()

        ignored_range = self.new_downloader(self.task_with_id("ignored-range"))
        ignored_range.total = 5
        ignored_range.ranges_supported = True
        ignored_range.final_url = self.task.url
        ignored_range.filename = "video.mp4"
        ignored_range._part_path(0).parent.mkdir(parents=True, exist_ok=True)
        ignored_range._part_path(0).write_bytes(b"old")
        full = StreamStub(
            self.task.url, 200, {"Content-Length": "5"}, chunks=[b"12345"]
        )
        with mock.patch.object(ignored_range, "_open_safe", return_value=full):
            ignored_range._run_single()
        self.assertEqual(ignored_range._part_path(0).read_bytes(), b"12345")
        ignored_range.session.close()

    def test_run_single_unknown_total_retry_and_error_paths(self):
        unknown = self.new_downloader(self.task_with_id("unknown-total"))
        unknown.final_url = self.task.url
        unknown.filename = "video.mp4"
        response = StreamStub(
            self.task.url, 200, {"Content-Length": "3"}, chunks=[b"abc"]
        )
        with mock.patch.object(unknown, "_open_safe", return_value=response):
            unknown._run_single()
        self.assertEqual(unknown.total, 3)
        self.assertEqual(unknown._part_path(0).read_bytes(), b"abc")
        unknown.session.close()

        retrying = self.new_downloader(self.task_with_id("retrying"))
        retrying.total = 4
        retrying.final_url = self.task.url
        retrying.filename = "video.mp4"
        first = StreamStub(self.task.url, 502, {"Content-Length": "0"})
        second = StreamStub(
            self.task.url, 200, {"Content-Length": "4"}, chunks=[b"abcd"]
        )
        with (
            mock.patch.object(retrying, "_open_safe", side_effect=[first, second]),
            mock.patch.object(retrying, "_wait_before_retry") as wait,
        ):
            retrying._run_single()
        wait.assert_called_once()
        self.assertEqual(retrying._part_path(0).read_bytes(), b"abcd")
        retrying.session.close()

        rejected = self.new_downloader(self.task_with_id("rejected"))
        rejected.total = 4
        rejected.final_url = self.task.url
        rejected.filename = "video.mp4"
        with mock.patch.object(
            rejected,
            "_open_safe",
            return_value=StreamStub(self.task.url, 416, {}),
        ):
            with self.assertRaises(DownloadError) as raised:
                rejected._run_single()
        self.assertEqual(raised.exception.code, "http_416")
        self.assertFalse(is_transient_error(raised.exception))
        self.assertFalse(rejected._part_path(0).exists())
        rejected.session.close()

        stalled = self.new_downloader(self.task_with_id("stalled"))
        stalled.total = 10
        stalled.final_url = self.task.url
        stalled.filename = "video.mp4"
        stalled._wait_before_retry = lambda *_args: None
        with (
            mock.patch.object(
                stalled,
                "_open_safe",
                return_value=StreamStub(
                    self.task.url, 200, {"Content-Length": "10"}, chunks=[]
                ),
            ),
            mock.patch("core.direct.MAX_PART_RETRIES", 0),
        ):
            with self.assertRaises(DownloadError) as raised:
                stalled._run_single()
        self.assertEqual(raised.exception.code, "stalled")
        self.assertTrue(is_transient_error(raised.exception))
        stalled.session.close()

        canceled = self.new_downloader(self.task_with_id("canceled"))
        canceled.total = 4
        canceled.cancel()
        with mock.patch.object(canceled, "_open_safe") as open_safe:
            canceled._run_single()
        open_safe.assert_not_called()
        canceled.session.close()

    def test_worker_success_invalid_range_and_200_fallback(self):
        self.downloader.total = 8
        self.downloader.ranges_supported = True
        self.downloader.etag = '"e1"'
        self.downloader.final_url = self.task.url
        self.downloader.filename = "video.mp4"
        response = StreamStub(
            self.task.url,
            206,
            {
                "Content-Length": "4",
                "Content-Range": "bytes 0-3/8",
                "ETag": '"e1"',
            },
            chunks=[b"abcd"],
        )
        with mock.patch.object(
            self.downloader, "_open_safe", return_value=response
        ) as open_safe:
            self.downloader._worker(0, {"start": 0, "end": 3})
        self.assertEqual(self.downloader._part_path(0).read_bytes(), b"abcd")
        self.assertIsNone(self.downloader._get_error())
        headers = open_safe.call_args.kwargs["headers"]
        self.assertEqual(headers["Range"], "bytes=0-3")
        self.assertEqual(headers["If-Range"], '"e1"')
        self.downloader.session.close()

        invalid = self.new_downloader(self.task_with_id("invalid-range"))
        invalid.total = 8
        invalid.etag = '"e1"'
        invalid.final_url = self.task.url
        invalid.filename = "video.mp4"
        bad_range = StreamStub(
            self.task.url,
            206,
            {"Content-Length": "4", "Content-Range": "bytes 2-5/8"},
            chunks=[b"abcd"],
        )
        with mock.patch.object(invalid, "_open_safe", return_value=bad_range):
            invalid._worker(0, {"start": 0, "end": 3})
        error = invalid._get_error()
        self.assertIsNotNone(error)
        self.assertEqual(error.code, "invalid_content_range")
        self.assertFalse(is_transient_error(error))
        invalid.session.close()

        fallback = self.new_downloader(self.task_with_id("range-fallback"))
        fallback.total = 8
        fallback.ranges_supported = True
        fallback.segments = [
            {"start": 0, "end": 3},
            {"start": 4, "end": 7},
        ]
        fallback._open_safe = mock.Mock(
            return_value=StreamStub(
                self.task.url, 200, {"Content-Length": "8"}
            )
        )
        fallback._worker(0, fallback.segments[0])
        self.assertTrue(fallback.range_failed.is_set())
        self.assertFalse(fallback._part_path(0).exists())
        self.assertIsNone(fallback._get_error())
        fallback.session.close()

    def test_worker_retries_transient_timeout_then_succeeds(self):
        self.downloader.total = 8
        self.downloader.etag = '"e1"'
        self.downloader.final_url = self.task.url
        self.downloader.filename = "video.mp4"
        first = StreamStub(
            self.task.url,
            206,
            {
                "Content-Length": "4",
                "Content-Range": "bytes 0-3/8",
                "ETag": '"e1"',
            },
            error=ue.ReadTimeoutError(None, "/video.mp4", "timed out"),
        )
        second = StreamStub(
            self.task.url,
            206,
            {
                "Content-Length": "4",
                "Content-Range": "bytes 0-3/8",
                "ETag": '"e1"',
            },
            chunks=[b"abcd"],
        )
        with (
            mock.patch.object(
                self.downloader, "_open_safe", side_effect=[first, second]
            ) as open_safe,
            mock.patch.object(self.downloader, "_wait_before_retry") as wait,
        ):
            self.downloader._worker(0, {"start": 0, "end": 3})
        self.assertEqual(open_safe.call_count, 2)
        wait.assert_called_once()
        self.assertEqual(self.downloader._part_path(0).read_bytes(), b"abcd")
        self.assertIsNone(self.downloader._get_error())
        self.downloader.session.close()

    def test_run_segmented_falls_back_to_single_when_range_ignored(self):
        downloader = self.new_downloader(self.task_with_id("segmented-fallback"))
        downloader.total = 8
        downloader.ranges_supported = True
        downloader.final_url = self.task.url
        downloader.filename = "video.mp4"
        downloader.segments = plan_segments(8, 2)
        response = StreamStub(self.task.url, 200, {"Content-Length": "8"})
        downloader._open_safe = mock.Mock(return_value=response)
        downloader._run_single = mock.Mock()
        downloader._run_segmented()
        downloader._run_single.assert_called_once_with()
        self.assertFalse(downloader.ranges_supported)
        self.assertEqual(len(downloader.segments), 1)
        self.assertEqual(downloader.segments[0], {"start": 0, "end": 7})
        self.assertTrue(downloader.part_dir.exists())
        downloader.session.close()

    def test_merge_single_segment_moves_part_and_writes_sidecar(self):
        downloader = self.new_downloader(self.task_with_id("single-merge"))
        downloader.total = 4
        downloader.filename = "video.mp4"
        downloader.segments = [{"start": 0, "end": 3}]
        downloader.part_dir.mkdir(parents=True, exist_ok=True)
        downloader._part_path(0).write_bytes(b"abcd")
        result = Path(downloader._merge_parts())
        self.assertEqual(result.read_bytes(), b"abcd")
        self.assertFalse(downloader.part_dir.exists())
        sidecar = self.out_dir / "video.mp4.sha256"
        self.assertTrue(sidecar.exists())
        self.assertIn("video.mp4", sidecar.read_text(encoding="utf-8"))
        downloader.session.close()

    def test_cleanup_removes_parts_and_run_detaches_shared_limiter(self):
        downloader = self.new_downloader()
        downloader.part_dir.mkdir(parents=True, exist_ok=True)
        downloader._part_path(0).write_bytes(b"x")
        downloader.cleanup()
        self.assertFalse(downloader.part_dir.exists())
        downloader.session.close()

        limiter = SharedRateLimiter(total_kbps=100)
        shared = DirectDownloader(
            self.task,
            self.config,
            lambda *_args: None,
            lambda *_args: None,
            lambda *_args: None,
            shared_limiter=limiter,
        )
        seen = []
        shared._run = lambda: seen.append(limiter.active) or "ok"
        self.assertEqual(shared.run(), "ok")
        self.assertEqual(seen, [1])
        self.assertEqual(limiter.active, 0)
        self.assertFalse(shared._limiter_attached)
        shared._run = mock.Mock(side_effect=RuntimeError("patladı"))
        with self.assertRaises(RuntimeError):
            shared.run()
        self.assertEqual(limiter.active, 0)
        shared.session.close()

    def test_download_error_mapping_preserves_kinds_and_prefix(self):
        mapping = DirectDownloader._as_download_error
        request_error = mapping(requests.ConnectionError("reset"), "önek")
        self.assertTrue(is_transient_error(request_error))
        self.assertIn("önek", str(request_error))
        timeout = mapping(ue.ReadTimeoutError(None, "/x", "timed out"))
        self.assertEqual(timeout.code, "timeout")
        disk = mapping(OSError(errno.ENOSPC, "disk dolu"))
        self.assertIsInstance(disk, DiskSpaceError)
        self.assertEqual(disk.code, "disk_space")
        original = TransientDownloadError("geçici", code="custom", retry_after=3)
        wrapped = mapping(original, "önek")
        self.assertEqual(wrapped.code, "custom")
        self.assertEqual(wrapped.retry_after, 3.0)
        self.assertIsInstance(wrapped, DownloadError)
        self.assertEqual(str(mapping(ValueError("bilinmeyen"))), "bilinmeyen")
        stream = DirectDownloader._stream_read_error(requests.Timeout("t"))
        self.assertTrue(is_transient_error(stream))
        self.assertIsNone(DirectDownloader._stream_read_error(ValueError("x")))
