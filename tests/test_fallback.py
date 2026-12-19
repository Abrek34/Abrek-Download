"""ffmpeg yedek indiricisi birim ve gerçek ffmpeg entegrasyon testleri."""

from __future__ import annotations

import functools
import http.server
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.binaries import find_ffmpeg, probe_file_streams
from core.fallback import (
    FallbackCanceled,
    FallbackError,
    FallbackPaused,
    FfmpegDownloader,
)
from core.sniff import DownloadCandidate


def make_config(directory: str | Path, **values):
    data = {
        "download_dir": str(directory),
        "ssl_verify": True,
        "proxy": "",
        "cookies_file": "",
        "allow_local_network": True,
    }
    data.update(values)
    return SimpleNamespace(
        download_dir=Path(directory),
        get=lambda key, default=None: data.get(key, default),
    )


def make_task(**values):
    data = {
        "id": "task-1",
        "url": "https://cdn.test/master.m3u8",
        "audio_url": "",
        "title": "Ornek Video",
        "quality": "best",
        "duration": 10,
        "referer": "",
        "page_url": "",
    }
    data.update(values)
    return SimpleNamespace(**data)


class FallbackUnitTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.out = Path(self.tempdir.name) / "out"
        self.out.mkdir()
        self.config = make_config(self.out)
        self.task = make_task()
        patcher = mock.patch("core.fallback.PARTS_DIR", Path(self.tempdir.name) / "parts")
        patcher.start()
        self.addCleanup(patcher.stop)

    def downloader(self, **kwargs):
        return FfmpegDownloader(
            self.task,
            self.config,
            lambda *_args: None,
            lambda *_args: None,
            lambda *_line: None,
            **kwargs,
        )

    def test_missing_ffmpeg_raises_clear_error(self):
        downloader = self.downloader()
        with mock.patch("core.fallback.find_ffmpeg", return_value=""):
            with self.assertRaises(FallbackError) as context:
                downloader.run()
        self.assertIn("ffmpeg", str(context.exception).lower())

    def test_command_includes_network_and_header_options(self):
        config = make_config(
            self.out,
            proxy="127.0.0.1:8080",
            ssl_verify=False,
        )
        task = make_task(referer="https://site.test/watch/1")
        downloader = FfmpegDownloader(
            task, config, url="https://cdn.test/video.m3u8"
        )
        with mock.patch("core.fallback.find_ffmpeg", return_value="/opt/ffmpeg"):
            cmd = downloader._build_command(
                ["https://cdn.test/video.m3u8"],
                self.out / "out.mp4",
                "mp4",
                ["-map", "0:v:0?"],
            )
        self.addCleanup(downloader.cleanup)
        self.assertEqual(cmd[0], "/opt/ffmpeg")
        # Kullanıcı proxy'si ve hassas başlıklar argv'ye girmez; ffmpeg
        # yalnızca filtrelenmiş yerel guard proxy'sine yönlenir.
        self.assertIn("-http_proxy", cmd)
        proxy_url = cmd[cmd.index("-http_proxy") + 1]
        self.assertTrue(proxy_url.startswith("http://127.0.0.1:"))
        self.assertNotIn("127.0.0.1:8080", " ".join(cmd))
        self.assertNotIn("-headers", cmd)
        self.assertNotIn("Referer", " ".join(cmd))
        self.assertIn("-tls_verify", cmd)
        self.assertEqual(cmd[cmd.index("-tls_verify") + 1], "0")
        self.assertIn("-user_agent", cmd)
        self.assertIn("-protocol_whitelist", cmd)
        whitelist = cmd[cmd.index("-protocol_whitelist") + 1]
        self.assertIn("http", whitelist)
        self.assertIn("https", whitelist)
        self.assertNotIn("file", whitelist)
        self.assertIn("-reconnect", cmd)
        self.assertIn("-progress", cmd)
        self.assertEqual(cmd[-1], str(self.out / "out.mp4"))
        guard = downloader._guard_proxy
        self.assertIsNotNone(guard)
        headers = downloader._guard_headers("https://cdn.test/video.m3u8")
        self.assertEqual(headers.get("Referer"), "https://site.test/watch/1")

    def test_nonstandard_hls_manifest_is_forced_as_hls_input(self):
        task = make_task(url="https://cdn.test/m3u/token", kind="hls")
        downloader = FfmpegDownloader(task, self.config, url=task.url)
        manifest = "#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1,\nhttps://cdn.test/process/seg0\n"
        with (
            mock.patch(
                "core.fallback.fetch_text",
                return_value=(manifest, task.url, "text/plain"),
            ) as fetch,
            mock.patch("core.fallback.find_ffmpeg", return_value="/opt/ffmpeg"),
        ):
            cmd = downloader._build_command(
                [task.url],
                self.out / "out.mp4",
                "mp4",
                ["-map", "0:v:0?", "-map", "0:a:0?"],
            )
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["accept"], "*/*")
        self.assertIn("-extension_picky", cmd)
        self.assertEqual(cmd[cmd.index("-extension_picky") + 1], "0")
        self.assertIn("-allowed_segment_extensions", cmd)
        self.assertEqual(cmd[cmd.index("-allowed_segment_extensions") + 1], "ALL")
        # HLS zorlaması -i girdisinden önce gelmeli.
        hls_flag = cmd.index("-f")
        input_index = cmd.index("-i")
        self.assertLess(hls_flag, input_index)
        self.assertEqual(cmd[hls_flag + 1], "hls")

    def test_non_hls_unknown_url_is_not_forced_as_hls(self):
        task = make_task(url="https://cdn.test/file", kind="hls")
        downloader = FfmpegDownloader(task, self.config, url=task.url)
        with mock.patch(
            "core.fallback.fetch_text",
            return_value=("<html>sayfa</html>", task.url, "text/html"),
        ):
            self.assertFalse(downloader._is_hls_url(task.url))

    def test_progress_lines_update_callback(self):
        events = []
        downloader = FfmpegDownloader(
            self.task,
            self.config,
            lambda *args: events.append(args),
        )
        state = {
            "bytes": 0,
            "time_us": 0,
            "speed": 0.0,
            "last_time": time.monotonic(),
            "last_bytes": 0,
        }
        downloader._handle_line("total_size=2048\n", state)
        downloader._handle_line("out_time_us=5000000\n", state)
        downloader._handle_line("progress=continue\n", state)
        downloader._handle_line("progress=end\n", state)
        self.assertTrue(events)
        self.assertEqual(events[0][0], 2048)
        self.assertTrue(any(item[2] == 50.0 for item in events))
        self.assertTrue(any(item[1] == 0 for item in events))
        self.assertEqual(events[-1][4], 5)

    def test_validation_rejects_missing_or_unexpected_streams(self):
        path = self.out / "probe.mp4"
        path.write_bytes(b"data")
        downloader = self.downloader()
        with mock.patch("core.fallback.probe_file_streams", return_value=(True, False)):
            with self.assertRaises(FallbackError):
                downloader._validate_output(path, expect_video=True, expect_audio=True)
        with mock.patch("core.fallback.probe_file_streams", return_value=(True, True)):
            with self.assertRaises(FallbackError):
                downloader._validate_output(path, expect_video=False, expect_audio=True)
        with mock.patch("core.fallback.probe_file_streams", return_value=(True, True)):
            downloader._validate_output(path, expect_video=True, expect_audio=True)

    def test_empty_output_rejected(self):
        path = self.out / "empty.mp4"
        path.write_bytes(b"")
        with self.assertRaises(FallbackError):
            self.downloader()._validate_output(
                path, expect_video=True, expect_audio=True
            )
        with self.assertRaises(FallbackError):
            self.downloader()._validate_output(
                self.out / "missing.mp4", expect_video=True, expect_audio=True
            )

    def test_pause_and_cancel_flags_raise(self):
        paused = self.downloader()
        paused.pause()
        with self.assertRaises(FallbackPaused):
            paused.run()
        canceled = self.downloader()
        canceled.cancel()
        with self.assertRaises(FallbackCanceled):
            canceled.run()

    def test_pair_tries_mp4_then_mkv(self):
        downloader = self.downloader(
            url="https://cdn.test/video.m3u8",
            audio_url="https://cdn.test/audio.m3u8",
        )
        calls = []

        def fake_attempt(input_urls, fmt, extension, maps, **kwargs):
            calls.append((input_urls, fmt, extension, maps, kwargs))
            if fmt == "mp4":
                raise FallbackError("mp4 olmadı")
            return "/tmp/out.mkv"

        with mock.patch.object(downloader, "_run_attempt", side_effect=fake_attempt):
            result = downloader._download_pair(
                "https://cdn.test/video.m3u8", "https://cdn.test/audio.m3u8"
            )
        self.assertEqual(result, "/tmp/out.mkv")
        self.assertEqual([call[1] for call in calls], ["mp4", "matroska"])
        self.assertIn("0:v:0?", calls[0][3])
        self.assertIn("1:a:0?", calls[0][3])

    def test_single_master_falls_back_to_extracted_hls_pair(self):
        downloader = self.downloader(url="https://cdn.test/master.m3u8")
        with (
            mock.patch.object(
                downloader, "_run_attempt", side_effect=FallbackError("tek deneme olmadı")
            ) as attempt,
            mock.patch(
                "core.fallback.fetch_hls_candidates",
                return_value=[
                    DownloadCandidate(
                        "https://cdn.test/video.m3u8",
                        "https://cdn.test/audio.m3u8",
                        "hls",
                    )
                ],
            ) as fetch_pairs,
            mock.patch.object(
                downloader, "_download_pair", return_value="/tmp/merged.mp4"
            ) as pair,
        ):
            result = downloader._download_single("https://cdn.test/master.m3u8")
        self.assertEqual(result, "/tmp/merged.mp4")
        self.assertEqual(attempt.call_count, 2)
        fetch_pairs.assert_called_once()
        pair.assert_called_once_with(
            "https://cdn.test/video.m3u8", "https://cdn.test/audio.m3u8"
        )

    def test_audio_quality_uses_mp3_then_m4a(self):
        task = make_task(quality="audio")
        downloader = FfmpegDownloader(task, self.config)
        calls = []

        def fake_attempt(input_urls, fmt, extension, maps, **kwargs):
            calls.append((input_urls, fmt, extension, maps, kwargs))
            if fmt == "mp3":
                raise FallbackError("mp3 olmadı")
            return "/tmp/song.m4a"

        with mock.patch.object(downloader, "_run_attempt", side_effect=fake_attempt):
            result = downloader.run()
        self.assertEqual(result, "/tmp/song.m4a")
        self.assertEqual(calls[0][1], "mp3")
        self.assertEqual(calls[1][1], "ipod")
        self.assertFalse(calls[0][4]["expect_video"])

    def test_video_only_and_audio_stream_modes(self):
        downloader = self.downloader(video_only=True)
        with mock.patch.object(downloader, "_run_attempt", return_value="/tmp/v.mp4") as run:
            self.assertEqual(downloader.run(), "/tmp/v.mp4")
        self.assertFalse(run.call_args.kwargs["expect_audio"])
        self.assertIn("-an", run.call_args.args[3])

        audio = FfmpegDownloader(self.task, self.config, audio_only=True)
        with mock.patch.object(audio, "_run_attempt", return_value="/tmp/a.m4a") as run:
            self.assertEqual(audio.run(), "/tmp/a.m4a")
        self.assertEqual(run.call_args.args[1], "ipod")
        self.assertFalse(run.call_args.kwargs["expect_video"])

    def test_cleanup_removes_temporary_files(self):
        downloader = self.downloader()
        tmp = downloader._new_tmp(".mp4")
        tmp.write_bytes(b"partial")
        self.assertTrue(tmp.exists())
        downloader.cleanup()
        self.assertFalse(tmp.exists())

    def test_redacted_command_masks_headers_and_proxies(self):
        visible = FfmpegDownloader._redacted_command(
            [
                "ffmpeg",
                "-headers",
                "Cookie: oturum=GIZLI\r\n",
                "-http_proxy",
                "http://kullanici:sifre@127.0.0.1:8080",
                "-i",
                "https://cdn.test/a.m3u8",
            ]
        )
        joined = " ".join(visible)
        self.assertNotIn("GIZLI", joined)
        self.assertNotIn("sifre", joined)
        self.assertIn("<gizli>", joined)

    def test_cookie_header_only_sends_matching_domain_cookies(self):
        cookie_file = Path(self.tempdir.name) / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsession\tSECRET\n"
            ".baska.test\tTRUE\t/\tFALSE\t0\tother\tDIGER\n",
            encoding="utf-8",
        )
        config = make_config(self.out, cookies_file=str(cookie_file))
        downloader = FfmpegDownloader(self.task, config)
        cookie = downloader._cookie_header("https://cdn.example.com/video.m3u8")
        self.assertIn("session=SECRET", cookie)
        self.assertNotIn("DIGER", cookie)
        self.assertEqual(
            downloader._cookie_header("https://baska-olmayan.test/video.m3u8"), ""
        )

    def test_cookie_header_respects_path_secure_host_and_expiry(self):
        cookie_file = Path(self.tempdir.name) / "cookies-extra.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsession\tSECRET\n"
            ".example.com\tTRUE\t/video\tFALSE\t0\tpathcookie\tPATH\n"
            ".example.com\tTRUE\t/\tTRUE\t0\tsecurecookie\tSEC\n"
            "cdn.example.com\tFALSE\t/\tFALSE\t0\thostonly\tHOST\n"
            ".example.com\tTRUE\t/\tFALSE\t1\texpired\tOLD\n",
            encoding="utf-8",
        )
        config = make_config(self.out, cookies_file=str(cookie_file))
        downloader = FfmpegDownloader(self.task, config)

        video_https = downloader._cookie_header(
            "https://cdn.example.com/video/master.m3u8"
        )
        self.assertIn("session=SECRET", video_https)
        self.assertIn("pathcookie=PATH", video_https)
        self.assertIn("securecookie=SEC", video_https)
        self.assertIn("hostonly=HOST", video_https)
        self.assertNotIn("OLD", video_https)

        other_https = downloader._cookie_header(
            "https://cdn.example.com/other/master.m3u8"
        )
        self.assertIn("session=SECRET", other_https)
        self.assertNotIn("pathcookie", other_https)

        video_http = downloader._cookie_header(
            "http://cdn.example.com/video/master.m3u8"
        )
        self.assertNotIn("securecookie", video_http)

        subdomain = downloader._cookie_header(
            "https://sub.cdn.example.com/video/master.m3u8"
        )
        self.assertNotIn("hostonly", subdomain)

        lookalike = downloader._cookie_header(
            "https://evil-example.com/video/master.m3u8"
        )
        self.assertEqual(lookalike, "")

    def test_missing_cookie_file_yields_empty_header(self):
        config = make_config(
            self.out, cookies_file=str(Path(self.tempdir.name) / "yok.txt")
        )
        downloader = FfmpegDownloader(self.task, config)
        self.assertEqual(
            downloader._cookie_header("https://cdn.example.com/video.m3u8"), ""
        )

    def test_audio_quality_uses_hls_audio_variant_when_master_fails(self):
        task = make_task(quality="audio")
        downloader = FfmpegDownloader(
            task,
            self.config,
            url="https://cdn.test/master.m3u8",
        )
        calls = []

        def fake_source(source):
            calls.append(source)
            if len(calls) == 1:
                raise FallbackError("master ses vermedi")
            return "/tmp/song.m4a"

        with (
            mock.patch.object(
                downloader, "_download_audio_source", side_effect=fake_source
            ),
            mock.patch(
                "core.fallback.fetch_hls_candidates",
                return_value=[
                    DownloadCandidate(
                        "https://cdn.test/video/720.m3u8",
                        "https://cdn.test/audio/tr.m3u8",
                        "hls",
                    )
                ],
            ) as fetch,
        ):
            result = downloader._download_audio_mp3()
        self.assertEqual(result, "/tmp/song.m4a")
        self.assertEqual(
            calls,
            [
                "https://cdn.test/master.m3u8",
                "https://cdn.test/audio/tr.m3u8",
            ],
        )
        fetch.assert_called_once()

    def test_successful_attempt_moves_file_to_unique_final_name(self):
        downloader = self.downloader(url="https://cdn.test/video.mp4")

        def fake_run(cmd):
            Path(cmd[-1]).write_bytes(b"merged")

        with (
            mock.patch.object(downloader, "_run_command", side_effect=fake_run),
            mock.patch.object(
                downloader, "_validate_output", return_value=None
            ) as validate,
        ):
            first = downloader._run_attempt(
                ["https://cdn.test/video.mp4"],
                "mp4",
                ".mp4",
                ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy"],
            )
            second = downloader._run_attempt(
                ["https://cdn.test/video.mp4"],
                "mp4",
                ".mp4",
                ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy"],
            )
        self.assertTrue(first.endswith("Ornek Video.mp4"))
        self.assertTrue(second.endswith("Ornek Video (1).mp4"))
        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).exists())
        self.assertTrue(Path(second).exists())
        self.assertEqual(validate.call_count, 2)

    def test_silent_video_policy_parses_truthy_values(self):
        cases = (
            (True, True),
            (False, False),
            (None, False),
            ("evet", True),
            ("yes", True),
            ("on", True),
            ("1", True),
            ("0", False),
            ("hayır", False),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                config = make_config(self.out, allow_silent_video=value)
                downloader = FfmpegDownloader(self.task, config)
                self.assertEqual(downloader._accepts_silent_video(), expected)

    def test_download_single_expect_audio_follows_silent_setting(self):
        for allow_silent, expected in ((False, True), (True, False)):
            with self.subTest(allow_silent=allow_silent):
                config = make_config(self.out, allow_silent_video=allow_silent)
                downloader = FfmpegDownloader(
                    self.task, config, url="https://cdn.test/movie.mp4"
                )
                with mock.patch.object(
                    downloader, "_run_attempt", return_value="/tmp/movie.mp4"
                ) as attempt:
                    result = downloader._download_single("https://cdn.test/movie.mp4")
                self.assertEqual(result, "/tmp/movie.mp4")
                self.assertEqual(
                    attempt.call_args.kwargs["expect_audio"], expected
                )

    def test_pair_and_audio_downloads_still_require_audio(self):
        config = make_config(self.out, allow_silent_video=True)
        downloader = FfmpegDownloader(self.task, config)
        with mock.patch.object(
            downloader, "_run_attempt", return_value="/tmp/out.mp4"
        ) as attempt:
            downloader._download_pair(
                "https://cdn.test/video.mp4", "https://cdn.test/audio.m4a"
            )
        self.assertTrue(attempt.call_args.kwargs["expect_audio"])

        with mock.patch.object(
            downloader, "_run_attempt", return_value="/tmp/out.mp3"
        ) as attempt:
            downloader._download_audio_source("https://cdn.test/audio.mp3")
        self.assertTrue(attempt.call_args.kwargs["expect_audio"])
        self.assertFalse(attempt.call_args.kwargs["expect_video"])


@unittest.skipUnless(find_ffmpeg(), "ffmpeg bulunamadı")
class FfmpegIntegrationTests(unittest.TestCase):
    """Gerçek ffmpeg ile ayrı ses/görüntü HLS akışı indirme testi."""

    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = find_ffmpeg()
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tempdir.name)
        cls.media_dir = cls.root / "media"
        cls.media_dir.mkdir()
        master = cls.media_dir / "master.m3u8"
        cmd = [
            cls.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x120:rate=15:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "48k",
            "-f",
            "hls",
            "-hls_time",
            "1",
            "-hls_playlist_type",
            "vod",
            "-var_stream_map",
            "v:0,agroup:aud a:0,agroup:aud,default:yes",
            "-master_pl_name",
            "master.m3u8",
            "-hls_segment_filename",
            str(cls.media_dir / "g_%v_%03d.ts"),
            str(cls.media_dir / "g_%v.m3u8"),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0 or not master.is_file():
            cls.tempdir.cleanup()
            raise unittest.SkipTest(
                "HLS test ortamı üretilemedi: " + (result.stderr or "").strip()[:200]
            )

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

        handler = functools.partial(QuietHandler, directory=str(cls.media_dir))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            name="ffmpeg-test-server",
            daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tempdir.cleanup()

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(dir=str(self.root)))
        self.addCleanup(shutil.rmtree, self.out, ignore_errors=True)
        self.config = make_config(self.out)
        self.base = f"http://127.0.0.1:{self.port}"
        patcher = mock.patch("core.fallback.PARTS_DIR", self.root / "parts")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_single_master_downloads_both_streams(self):
        task = make_task(url=f"{self.base}/master.m3u8", title="Tek Master", duration=1)
        events = []
        downloader = FfmpegDownloader(
            task,
            self.config,
            lambda *args: events.append(args),
        )
        path = downloader.run()
        self.assertTrue(Path(path).is_file())
        self.assertTrue(path.endswith("Tek Master.mp4"))
        self.assertEqual(probe_file_streams(path), (True, True))
        self.assertTrue(events)
        self.assertEqual(list(self.out.glob(".abrek-*")), [])

    def test_separate_video_and_audio_pair_is_merged(self):
        task = make_task(
            url=f"{self.base}/g_0.m3u8",
            audio_url=f"{self.base}/g_1.m3u8",
            title="Ayrı Akış",
            duration=1,
        )
        path = FfmpegDownloader(task, self.config).run()
        self.assertTrue(Path(path).is_file())
        self.assertEqual(probe_file_streams(path), (True, True))

    def test_audio_quality_produces_audio_only(self):
        task = make_task(url=f"{self.base}/master.m3u8", title="Sadece Ses", quality="audio", duration=1)
        path = FfmpegDownloader(task, self.config).run()
        self.assertTrue(Path(path).is_file())
        self.assertIn(Path(path).suffix, {".mp3", ".m4a"})
        self.assertEqual(probe_file_streams(path), (False, True))


if __name__ == "__main__":
    unittest.main()
