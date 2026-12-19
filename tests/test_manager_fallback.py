"""İndirme yöneticisi ffmpeg/sayfa tarama kurtarma testleri."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.errors import (
    DiskSpaceError,
    DrmProtectedError,
    DownloadError,
    PermanentDownloadError,
)
from core.fallback import FallbackError
from core.manager import DownloadManager, TaskCanceled, TaskPaused
from core.models import DownloadTask
from core.sniff import DownloadCandidate, SniffedStream


def make_manager(directory: str | Path):
    manager = DownloadManager.__new__(DownloadManager)
    manager.lock = threading.RLock()
    manager.tasks = {}
    manager.captures = []
    manager.controllers = {}
    manager.active_ids = set()
    manager.threads = {}
    manager.pause_requested = set()
    manager.cancel_requested = set()
    manager._wake = threading.Event()
    manager._finish_action_done = True
    values = {
        "download_dir": str(directory),
        "ssl_verify": True,
        "proxy": "",
        "cookies_file": "",
        "cookies_browser": "none",
        "auto_retry": False,
        "auto_retry_limit": 0,
        "shutdown_on_finish": "none",
        "max_concurrent": 2,
        "allow_local_network": True,
    }
    manager.config = SimpleNamespace(
        download_dir=Path(directory),
        get=lambda key, default=None: values.get(key, default),
    )
    manager._save_locked = mock.Mock()
    manager._cleanup_parts = mock.Mock()
    manager._prepare_av_pair = mock.Mock()
    return manager


class FallbackPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.manager = make_manager(self.tempdir.name)

    def test_skip_rules(self):
        self.assertFalse(
            self.manager._should_try_fallback(DrmProtectedError("DRM korumalı"), "t1")
        )
        self.assertFalse(
            self.manager._should_try_fallback(DiskSpaceError("disk dolu"), "t1")
        )
        self.assertTrue(
            self.manager._should_try_fallback(
                PermanentDownloadError("ses akışı yok", code="missing_stream"), "t1"
            )
        )
        self.assertTrue(
            self.manager._should_try_fallback(
                DownloadError("bilinmeyen hata", code="unknown"), "t1"
            )
        )
        text_disk = PermanentDownloadError("No space left on device")
        self.assertFalse(self.manager._should_try_fallback(text_disk, "t1"))
        self.manager.pause_requested.add("t1")
        self.assertFalse(
            self.manager._should_try_fallback(PermanentDownloadError("hata"), "t1")
        )

    def test_missing_ffmpeg_returns_empty_without_sniffing(self):
        task = DownloadTask(url="https://site.test/watch/1", kind="page")
        self.manager.tasks[task.id] = task
        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=False),
            mock.patch("core.manager.sniff_page") as sniff,
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "")
        sniff.assert_not_called()

    def test_recovery_tries_primary_then_hls_pair_from_sniffed_page(self):
        task = DownloadTask(
            url="https://site.test/watch/1",
            page_url="https://site.test/watch/1",
            kind="page",
            quality="best",
            title="Sniff Test",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream(
                "https://cdn.test/hls/master.m3u8",
                "hls",
                "",
                130,
                "page",
            )
        ]
        pairs = [
            DownloadCandidate(
                "https://cdn.test/hls/video.m3u8",
                "https://cdn.test/hls/audio.m3u8",
                "hls",
            )
        ]
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            if len(calls) == 1:
                raise FallbackError("ana adres ffmpeg ile olmadı")
            return "/tmp/merged.mp4"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams) as sniff,
            mock.patch("core.manager.fetch_hls_candidates", return_value=pairs) as fetch,
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("ses yok", code="missing_stream"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "/tmp/merged.mp4")
        self.assertEqual(
            calls,
            [
                ("https://site.test/watch/1", ""),
                (
                    "https://cdn.test/hls/video.m3u8",
                    "https://cdn.test/hls/audio.m3u8",
                ),
            ],
        )
        sniff.assert_called_once()
        fetch.assert_called_once()
        self.assertEqual(task.url, "https://cdn.test/hls/video.m3u8")
        self.assertEqual(task.audio_url, "")
        self.assertIn("Sayfada 1 medya bağlantısı bulundu.", task.log_tail)
        self.assertIn("FFmpeg yedeği başarılı.", task.log_tail)

    def test_recovery_uses_sniffed_direct_candidate(self):
        task = DownloadTask(
            url="https://site.test/watch/2",
            page_url="https://site.test/watch/2",
            kind="page",
            quality="best",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream(
                "https://cdn.test/video/clip.mp4", "direct", "video", 40
            ),
            SniffedStream("https://cdn.test/audio/clip.m4a", "direct", "audio", 40),
        ]
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            if len(calls) == 1:
                raise FallbackError("ana adres olmadı")
            return "/tmp/fallback.mp4"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams),
            mock.patch("core.manager.fetch_hls_candidates", return_value=[]),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "/tmp/fallback.mp4")
        self.assertEqual(
            calls[1],
            ("https://cdn.test/video/clip.mp4", "https://cdn.test/audio/clip.m4a"),
        )

    def test_recovery_skips_duplicate_primary_and_returns_empty_when_all_fail(self):
        task = DownloadTask(
            url="https://site.test/watch/3",
            page_url="https://site.test/watch/3",
            kind="page",
        )
        self.manager.tasks[task.id] = task
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            raise FallbackError("olmadı")

        streams = [
            SniffedStream("https://site.test/watch/3", "direct", "", 10),
            SniffedStream("https://site.test/watch/3", "direct", "", 10),
        ]
        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams) as sniff,
            mock.patch("core.manager.fetch_hls_candidates", return_value=[]),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "")
        # Ana adres bir kez denenir; sniff'te tekrar gelen aynı adres atlanır.
        self.assertEqual(calls, [("https://site.test/watch/3", "")])
        sniff.assert_called_once()

    def test_audio_quality_recovery_prefers_audio_stream(self):
        task = DownloadTask(
            url="https://site.test/watch/audio",
            page_url="https://site.test/watch/audio",
            kind="page",
            quality="audio",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream(
                "https://cdn.test/hls/master.m3u8",
                "hls",
                "",
                130,
                "page",
            )
        ]
        pairs = [
            DownloadCandidate(
                "https://cdn.test/hls/video.m3u8",
                "https://cdn.test/hls/audio.m3u8",
                "hls",
            )
        ]
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            if len(calls) == 1:
                raise FallbackError("ana adres ses vermedi")
            return "/tmp/recovered.m4a"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams),
            mock.patch("core.manager.fetch_hls_candidates", return_value=pairs),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("ses yok", code="missing_audio"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "/tmp/recovered.m4a")
        self.assertEqual(
            calls,
            [
                ("https://site.test/watch/audio", ""),
                ("https://cdn.test/hls/audio.m3u8", ""),
            ],
        )
        self.assertEqual(task.url, "https://cdn.test/hls/audio.m3u8")

    def test_audio_quality_prefers_source_audio_url(self):
        task = DownloadTask(
            url="https://site.test/video.m3u8",
            kind="hls",
            quality="audio",
        )
        self.manager.tasks[task.id] = task
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            return "/tmp/audio.m4a"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("ses yok", code="missing_audio"),
                source_url="https://site.test/video.m3u8",
                source_audio_url="https://site.test/audio.m3u8",
            )
        self.assertEqual(result, "/tmp/audio.m4a")
        self.assertEqual(
            calls,
            [("https://site.test/audio.m3u8", "")],
        )

    def test_recovery_uses_page_ytdlp_when_captured_manifest_expires(self):
        task = DownloadTask(
            url=(
                "https://vd733.okcdn.ru/expires/123/dash4_11243559979625."
                "COmU_Oik0AJA6Yz9sr4aUArI-KE3WuZq4g.mpd"
            ),
            page_url="https://izlefilm.net/film/recep-ivedik",
            referer="https://izlefilm.net/film/recep-ivedik",
            kind="dash",
            quality="best",
            title="Recep İvedik (2008) — Film İzle",
        )
        self.manager.tasks[task.id] = task
        out = Path(self.tempdir.name) / "Recep Ivedik.mp4"
        out.write_bytes(b"media")
        instances = []

        class FakeYtDlp:
            def __init__(
                self,
                task_arg,
                config,
                progress_cb,
                status_cb,
                log_cb,
                metadata_cb,
                audio_only=False,
                video_only=False,
            ):
                self.task = task_arg
                self.metadata_cb = metadata_cb
                self.audio_only = audio_only
                instances.append(self)

            def pause(self):
                pass

            def cancel(self):
                pass

            def run(self):
                self.metadata_cb(
                    {
                        "title": "18321.tr",
                        "duration": 6100,
                        "extractor": "Odnoklassniki",
                    }
                )
                return str(out)

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(
                self.manager,
                "_run_ffmpeg_candidate",
                side_effect=FallbackError("HTTP 400"),
            ) as ffmpeg,
            mock.patch("core.manager.YtDlpDownloader", FakeYtDlp),
            mock.patch("core.manager.sniff_page") as sniff,
            mock.patch.object(self.manager, "_validate_final_media") as validate,
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("HTTP Error 400", code="http_400"),
                source_url=task.url,
                source_audio_url="",
            )

        self.assertEqual(result, str(out))
        self.assertEqual(len(instances), 1)
        page_task = instances[0].task
        self.assertEqual(page_task.url, "https://izlefilm.net/film/recep-ivedik")
        self.assertEqual(page_task.audio_url, "")
        self.assertEqual(page_task.referer, "")
        self.assertEqual(page_task.kind, "dash")
        self.assertFalse(instances[0].audio_only)
        self.assertEqual(task.title, "Recep İvedik (2008) — Film İzle")
        self.assertEqual(task.url, "https://izlefilm.net/film/recep-ivedik")
        self.assertEqual(task.kind, "page")
        self.assertEqual(task.referer, "")
        self.assertEqual(task.extractor, "Odnoklassniki")
        ffmpeg.assert_called_once()
        sniff.assert_not_called()
        validate.assert_called_once_with(task, str(out))

    def test_recovery_continues_to_sniff_when_page_ytdlp_fails(self):
        task = DownloadTask(
            url="https://cdn.test/hls/old.m3u8",
            page_url="https://site.test/watch/4",
            referer="https://site.test/watch/4",
            kind="hls",
            quality="best",
            title="Sayfa Filmi",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream(
                "https://cdn.test/hls/fresh.m3u8", "hls", "", 130, "page"
            )
        ]
        calls = []

        class FailingYtDlp:
            def __init__(self, *args, **kwargs):
                pass

            def pause(self):
                pass

            def cancel(self):
                pass

            def run(self):
                raise PermanentDownloadError("sayfada uygun video yok")

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            if url == "https://cdn.test/hls/old.m3u8":
                raise FallbackError("eski adres")
            return "/tmp/fresh.mp4"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(
                self.manager, "_run_ffmpeg_candidate", side_effect=fake_run
            ),
            mock.patch("core.manager.YtDlpDownloader", FailingYtDlp),
            mock.patch("core.manager.sniff_page", return_value=streams) as sniff,
            mock.patch("core.manager.fetch_hls_candidates", return_value=[]),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("HTTP Error 400", code="http_400"),
                source_url=task.url,
                source_audio_url="",
            )

        self.assertEqual(result, "/tmp/fresh.mp4")
        self.assertEqual(
            calls,
            [
                ("https://cdn.test/hls/old.m3u8", ""),
                ("https://cdn.test/hls/fresh.m3u8", ""),
            ],
        )
        sniff.assert_called_once()
        self.assertEqual(task.url, "https://cdn.test/hls/fresh.m3u8")
        self.assertIn("Sayfa yt-dlp başarısız:", task.log_tail)

    def test_recovery_translates_fallback_pause(self):
        task = DownloadTask(url="https://site.test/a.m3u8", kind="hls")
        self.manager.tasks[task.id] = task

        def fake_run(task_id, task_arg, url, audio_url=""):
            raise TaskPaused()

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
        ):
            with self.assertRaises(TaskPaused):
                self.manager._recover_with_fallback(
                    task.id,
                    task,
                    PermanentDownloadError("hata"),
                    source_url=task.url,
                    source_audio_url="",
                )


class ManagerBlockedCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.manager = make_manager(self.tempdir.name)
        values = {
            "download_dir": self.tempdir.name,
            "ssl_verify": True,
            "proxy": "",
            "cookies_file": "",
            "cookies_browser": "none",
            "auto_retry": False,
            "auto_retry_limit": 0,
            "shutdown_on_finish": "none",
            "max_concurrent": 2,
            "allow_local_network": False,
        }
        self.manager.config = SimpleNamespace(
            download_dir=Path(self.tempdir.name),
            get=lambda key, default=None: values.get(key, default),
        )

    def test_private_sniffed_candidates_are_skipped_without_network_attempt(self):
        task = DownloadTask(
            url="https://93.184.216.34/watch",
            page_url="https://93.184.216.34/watch",
            kind="page",
            quality="best",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream("http://127.0.0.1/evil.m3u8", "hls", "", 130),
            SniffedStream("https://10.0.0.7/evil.mpd", "dash", "", 130),
            SniffedStream("http://192.168.1.8/evil.mp4", "direct", "video", 40),
        ]
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            raise FallbackError("ana adres olmadı")

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams) as sniff,
            mock.patch("core.manager.fetch_hls_candidates") as fetch_hls,
            mock.patch("core.manager.fetch_dash_candidates") as fetch_dash,
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "")
        self.assertEqual(calls, [("https://93.184.216.34/watch", "")])
        sniff.assert_called_once()
        fetch_hls.assert_not_called()
        fetch_dash.assert_not_called()
        self.assertIn("Güvenlik: yerel ağ adresi atlandı", task.log_tail)

    def test_private_audio_url_in_hls_pair_is_not_passed_to_ffmpeg(self):
        task = DownloadTask(
            url="https://93.184.216.34/watch",
            page_url="https://93.184.216.34/watch",
            kind="page",
            quality="best",
        )
        self.manager.tasks[task.id] = task
        streams = [
            SniffedStream("https://93.184.216.34/master.m3u8", "hls", "", 130)
        ]
        pairs = [
            DownloadCandidate(
                "https://93.184.216.34/video.m3u8",
                "http://127.0.0.1/audio.m3u8",
                "hls",
            )
        ]
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            if len(calls) == 1:
                raise FallbackError("ana adres olmadı")
            return "/tmp/recovered.mp4"

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=streams),
            mock.patch("core.manager.fetch_hls_candidates", return_value=pairs),
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "/tmp/recovered.mp4")
        self.assertEqual(
            calls,
            [
                ("https://93.184.216.34/watch", ""),
                ("https://93.184.216.34/video.m3u8", ""),
            ],
        )
        self.assertIn("http://127.0.0.1/audio.m3u8", task.log_tail)
        self.assertNotIn("http://127.0.0.1/audio.m3u8", str(calls))

    def test_private_sniff_page_is_not_fetched(self):
        task = DownloadTask(
            url="https://93.184.216.34/primary.m3u8",
            page_url="http://127.0.0.1/admin",
            referer="",
            kind="hls",
            quality="best",
        )
        self.manager.tasks[task.id] = task
        calls = []

        def fake_run(task_id, task_arg, url, audio_url=""):
            calls.append((url, audio_url))
            raise FallbackError("ana adres olmadı")

        with (
            mock.patch("core.manager.FfmpegDownloader.available", return_value=True),
            mock.patch.object(self.manager, "_run_ffmpeg_candidate", side_effect=fake_run),
            mock.patch("core.manager.sniff_page", return_value=[]) as sniff,
        ):
            result = self.manager._recover_with_fallback(
                task.id,
                task,
                PermanentDownloadError("hata"),
                source_url=task.url,
                source_audio_url="",
            )
        self.assertEqual(result, "")
        # page_url engellendi; source_url (aynı sayfa) taranır.
        self.assertEqual(sniff.call_count, 1)
        self.assertEqual(sniff.call_args.args[0], task.url)
        self.assertIn("http://127.0.0.1/admin", task.log_tail)


class ManagerRunTaskFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.manager = make_manager(self.tempdir.name)

    def add_task(self, **kwargs):
        task = DownloadTask(
            url=kwargs.pop("url", "https://site.test/watch/1"),
            kind=kwargs.pop("kind", "page"),
            quality=kwargs.pop("quality", "best"),
            status="downloading",
            **kwargs,
        )
        self.manager.tasks[task.id] = task
        return task

    def test_primary_failure_recovers_and_completes(self):
        task = self.add_task()
        output = Path(self.tempdir.name) / "done.mp4"
        output.write_bytes(b"media")
        primary_error = PermanentDownloadError("ses akışı yok", code="missing_stream")

        def fail_primary(task_arg, task_id, mode):
            raise primary_error

        self.manager._run_primary = fail_primary
        with mock.patch.object(
            self.manager, "_recover_with_fallback", return_value=str(output)
        ) as recover:
            self.manager._run_task(task.id)
        self.assertEqual(task.status, "completed")
        self.assertEqual(task.filepath, str(output))
        self.assertEqual(task.progress, 100.0)
        self.assertEqual(task.error, "")
        self.assertEqual(task.audio_url, "")
        recover.assert_called_once()
        self.assertIs(recover.call_args.args[2], primary_error)
        self.assertEqual(recover.call_args.kwargs["source_url"], task.url)

    def test_primary_failure_without_recovery_keeps_primary_error(self):
        task = self.add_task()
        error = PermanentDownloadError("hâlâ bozuk", code="missing_stream")

        def fail_primary(task_arg, task_id, mode):
            raise error

        self.manager._run_primary = fail_primary
        with mock.patch.object(
            self.manager, "_recover_with_fallback", return_value=""
        ) as recover:
            self.manager._run_task(task.id)
        recover.assert_called_once()
        self.assertEqual(task.status, "error")
        self.assertIn("hâlâ bozuk", task.error)

    def test_drm_and_disk_errors_do_not_trigger_recovery(self):
        for error in (
            DrmProtectedError("Bu video DRM korumalı"),
            DiskSpaceError("disk dolu"),
        ):
            with self.subTest(error=type(error).__name__):
                self.manager = make_manager(self.tempdir.name)
                task = self.add_task()

                def fail_primary(task_arg, task_id, mode, error=error):
                    raise error

                self.manager._run_primary = fail_primary
                with mock.patch.object(
                    self.manager, "_recover_with_fallback"
                ) as recover:
                    self.manager._run_task(task.id)
                recover.assert_not_called()
                self.assertEqual(task.status, "error")
                self.assertIn(str(error), task.error)

    def test_fallback_pause_and_cancel_update_status(self):
        for exception, expected in ((TaskPaused(), "paused"), (TaskCanceled(), "canceled")):
            with self.subTest(expected=expected):
                self.manager = make_manager(self.tempdir.name)
                task = self.add_task()

                def fail_primary(task_arg, task_id, mode):
                    raise PermanentDownloadError("hata", code="missing_stream")

                self.manager._run_primary = fail_primary
                with mock.patch.object(
                    self.manager, "_recover_with_fallback", side_effect=exception
                ):
                    self.manager._run_task(task.id)
                self.assertEqual(task.status, expected)

    def test_primary_validation_failure_deletes_silent_output(self):
        task = self.add_task()
        output = Path(self.tempdir.name) / "silent.mp4"
        output.write_bytes(b"video-only")
        fake_downloader = mock.Mock()
        fake_downloader.run.return_value = str(output)

        with (
            mock.patch("core.manager.YtDlpDownloader", return_value=fake_downloader),
            mock.patch.object(
                self.manager,
                "_validate_final_media",
                side_effect=PermanentDownloadError("ses yok", code="missing_audio"),
            ),
        ):
            with self.assertRaises(PermanentDownloadError):
                self.manager._run_primary(task, task.id, "ytdlp")
        self.assertFalse(output.exists())

    def test_pair_download_failure_deletes_completed_video_file(self):
        task = self.add_task(
            url="https://site.test/video",
            audio_url="https://site.test/audio.m4a",
        )
        video = Path(self.tempdir.name) / "v.mp4"
        video.write_bytes(b"video-only")
        with mock.patch.object(
            self.manager,
            "_download_one",
            side_effect=[str(video), RuntimeError("ses indirilemedi")],
        ):
            with self.assertRaises(RuntimeError):
                self.manager._run_primary(task, task.id, "ytdlp")
        self.assertFalse(video.exists())

    def test_merge_failure_cleans_partial_files_and_allows_fallback(self):
        task = self.add_task(
            url="https://site.test/video",
            audio_url="https://site.test/audio.m4a",
        )
        video = Path(self.tempdir.name) / "v.mp4"
        audio = Path(self.tempdir.name) / "a.m4a"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        with (
            mock.patch.object(
                self.manager, "_download_one", side_effect=[str(video), str(audio)]
            ),
            mock.patch.object(
                self.manager, "_merge_av", side_effect=RuntimeError("ffmpeg hata")
            ),
            mock.patch.object(self.manager, "_find_combined_stream", return_value=""),
        ):
            with self.assertRaises(PermanentDownloadError) as context:
                self.manager._run_primary(task, task.id, "ytdlp")
        self.assertEqual(context.exception.code, "merge_failed")
        self.assertFalse(video.exists())
        self.assertFalse(audio.exists())
        self.assertEqual(task.audio_url, "")

    def test_primary_fallback_disabled_for_disk_error_task_not_recovered(self):
        # _run_primary gerçek indirme yapmadan disk hatası fırlatırsa kurtarma yok.
        task = self.add_task()

        def fail_primary(task_arg, task_id, mode):
            raise PermanentDownloadError("No space left on device", code="disk_space")

        self.manager._run_primary = fail_primary
        with mock.patch.object(self.manager, "_recover_with_fallback") as recover:
            self.manager._run_task(task.id)
        recover.assert_not_called()
        self.assertEqual(task.status, "error")


if __name__ == "__main__":
    unittest.main()
