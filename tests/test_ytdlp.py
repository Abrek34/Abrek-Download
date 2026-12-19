"""yt-dlp indiricisinin son dosya çözümleme testleri."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.errors import (
    DownloadError,
    DrmProtectedError,
    PermanentDownloadError,
    TransientDownloadError,
)
from core.guard_proxy import GuardProxyError
from core.i18n import t
from core.ytdlp import (
    DownloadCanceled,
    DownloadPaused,
    YtDlpDownloader,
    _opaque_media_title,
    build_format_selector,
    extract_playlist_info,
    playlist_entry_url,
    secure_header_config,
    ssl_verify_args,
    youtube_extra_args,
)


class PlaylistEntryUrlTests(unittest.TestCase):
    def test_prefers_full_webpage_url(self):
        self.assertEqual(
            playlist_entry_url(
                {},
                {
                    "url": "https://www.youtube.com/watch?v=abc",
                    "webpage_url": "https://www.youtube.com/watch?v=abc",
                },
            ),
            "https://www.youtube.com/watch?v=abc",
        )

    def test_builds_youtube_url_from_bare_id(self):
        self.assertEqual(
            playlist_entry_url(
                {"extractor_key": "Youtube"},
                {"id": "abc123", "url": "abc123"},
            ),
            "https://www.youtube.com/watch?v=abc123",
        )

    def test_rejects_unknown_bare_id(self):
        self.assertEqual(
            playlist_entry_url({}, {"id": "abc123", "url": "abc123"}),
            "",
        )


class FormatSelectorTests(unittest.TestCase):
    def test_best_requires_audio_for_combined_fallbacks(self):
        selector = build_format_selector("best")
        self.assertIn("bv*[ext=mp4]+ba[ext=m4a]", selector)
        self.assertIn("b[ext=mp4][acodec!=?none][vcodec!=?none]", selector)
        self.assertIn("b[acodec!=?none][vcodec!=?none]", selector)

    def test_quality_selector_keeps_height_limit_and_audio(self):
        selector = build_format_selector("480")
        self.assertIn("height<=480", selector)
        self.assertIn("acodec!=?none", selector)
        self.assertIn("vcodec!=?none", selector)

    def test_audio_selector_is_audio_only(self):
        self.assertEqual(build_format_selector("audio"), "ba[ext=m4a]/ba/b")

    def test_opaque_media_title_detection(self):
        self.assertTrue(_opaque_media_title("A" * 120))
        self.assertFalse(_opaque_media_title("Eşref Tek Amazon Prime 1.Sezon"))
        self.assertFalse(_opaque_media_title("https://site.test/" + "a" * 120))


class FinalPathTests(unittest.TestCase):
    def make_downloader(self, directory: str, video_id: str = "abc123") -> YtDlpDownloader:
        downloader = YtDlpDownloader.__new__(YtDlpDownloader)
        downloader.config = SimpleNamespace(download_dir=Path(directory))
        downloader.final_file = Path(directory) / "missing_path.txt"
        downloader._final_hint = ""
        downloader._dest_paths = []
        downloader._start_time = time.time() - 30
        downloader.audio_only = False
        downloader._video_id = video_id
        return downloader

    def test_final_marker_is_captured(self):
        downloader = YtDlpDownloader.__new__(YtDlpDownloader)
        downloader._tail = []
        downloader._final_hint = ""
        downloader._handle_line("@@VA_FINAL@@/tmp/Video [abc123].mp4")
        self.assertEqual(downloader._final_hint, "/tmp/Video [abc123].mp4")

    def test_fallback_prefers_matching_video_id(self):
        with tempfile.TemporaryDirectory() as directory:
            wrong = Path(directory) / "Baska [zzz999].mp4"
            right = Path(directory) / "Video [abc123].mp4"
            wrong.write_bytes(b"wrong")
            right.write_bytes(b"right")
            downloader = self.make_downloader(directory)
            self.assertEqual(downloader._read_final_path(), str(right))

    def test_fallback_without_video_id_does_not_guess(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "Video [abc123].mp4").write_bytes(b"data")
            downloader = self.make_downloader(directory, video_id="")
            self.assertEqual(downloader._read_final_path(), "")


class DownloadCommandTests(unittest.TestCase):
    def test_command_passes_discovered_ffmpeg_to_ytdlp(self):
        from unittest import mock

        from core.ytdlp import YtDlpDownloader

        with tempfile.TemporaryDirectory() as directory:
            task = SimpleNamespace(
                id="task-1",
                url="https://site.test/watch/1",
                title="Demo",
                referer="",
                quality="best",
            )
            config = SimpleNamespace(
                download_dir=Path(directory),
                get=lambda key, default=None: {
                    "download_dir": directory,
                    "cookies_browser": "none",
                    "cookies_file": "",
                    "proxy": "",
                    "ssl_verify": True,
                    "speed_limit_kbps": 0,
                    "connections": 4,
                    "download_subtitles": False,
                }.get(key, default),
            )
            downloader = YtDlpDownloader(
                task,
                config,
                lambda *_args: None,
                lambda *_args: None,
            )
            with (
                mock.patch(
                    "core.ytdlp.ytdlp_ffmpeg_args",
                    return_value=["--ffmpeg-location", "/opt/ffmpeg/bin/ffmpeg"],
                ),
                mock.patch("core.ytdlp.PARTS_DIR", Path(directory) / "parts"),
            ):
                cmd = downloader._build_download_command()
        self.assertIn("--ffmpeg-location", cmd)
        index = cmd.index("--ffmpeg-location")
        self.assertEqual(cmd[index + 1], "/opt/ffmpeg/bin/ffmpeg")
        self.assertEqual(cmd[-1], "https://site.test/watch/1")

    def test_hls_task_sends_relaxed_accept_and_uses_task_title(self):
        from unittest import mock

        from core.ytdlp import YtDlpDownloader

        with tempfile.TemporaryDirectory() as directory:
            task = SimpleNamespace(
                id="task-hls",
                kind="hls",
                url="https://hotstream.club/m3u/" + "A" * 120,
                title="Eşref Tek Amazon Prime 1.Sezon",
                referer="https://hdcehennemi.com/film/",
                quality="best",
            )
            config = SimpleNamespace(
                download_dir=Path(directory),
                get=lambda key, default=None: {
                    "download_dir": directory,
                    "cookies_browser": "none",
                    "cookies_file": "",
                    "proxy": "",
                    "ssl_verify": True,
                    "speed_limit_kbps": 0,
                    "connections": 4,
                    "download_subtitles": False,
                }.get(key, default),
            )
            downloader = YtDlpDownloader(
                task,
                config,
                lambda *_args: None,
                lambda *_args: None,
            )
            with mock.patch("core.ytdlp.PARTS_DIR", Path(directory) / "parts"):
                cmd = downloader._build_download_command()
        self.assertIn("Accept:*/*", cmd)
        template = cmd[cmd.index("--output") + 1]
        self.assertIn("Eşref Tek Amazon Prime 1.Sezon", template)
        self.assertTrue(template.endswith("[%(id).12B].%(ext)s"))

    def test_page_task_keeps_default_accept_header(self):
        from core.ytdlp import YtDlpDownloader

        downloader = YtDlpDownloader.__new__(YtDlpDownloader)
        downloader.task = SimpleNamespace(
            kind="page",
            url="https://site.test/watch/1",
            referer="",
        )
        args = downloader._header_args()
        self.assertNotIn("Accept:*/*", args)


class _FakeGuardProxy:
    instances: list["_FakeGuardProxy"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.url = "http://127.0.0.1:45678"
        self.ca_file = ""
        type(self).instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def start(self):
        return self

    def close(self):
        pass


def _capture_header_config(cmd, captured):
    captured["cmd"] = list(cmd)
    if "--config-locations" not in cmd:
        return
    path = cmd[cmd.index("--config-locations") + 1]
    captured["config_path"] = path
    captured["config_text"] = Path(path).read_text(encoding="utf-8")
    captured["config_mode"] = stat.S_IMODE(os.stat(path).st_mode)


class SecureHeaderArgvTests(unittest.TestCase):
    def setUp(self):
        _FakeGuardProxy.instances.clear()
        self.addCleanup(setattr, _FakeGuardProxy, "instances", [])
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

    def test_secure_header_config_is_private_temporary_and_cleaned(self):
        captured = {}
        with secure_header_config(
            {
                "Referer": "https://ref.test/watch?token=REF_SECRET",
                "Bad\nName": "ignored",
                "Empty": "   ",
            }
        ) as args:
            self.assertEqual(args[0], "--config-locations")
            config_path = args[1]
            self.assertEqual(
                stat.S_IMODE(os.stat(config_path).st_mode), 0o600
            )
            captured["text"] = Path(config_path).read_text(encoding="utf-8")
        self.assertFalse(os.path.exists(config_path))
        self.assertIn("Referer:https://ref.test/watch?token=REF_SECRET", captured["text"])
        self.assertNotIn("ignored", captured["text"])

        with secure_header_config({"Referer": ""}) as empty_args:
            self.assertEqual(empty_args, [])

    def test_extract_playlist_info_does_not_expose_referer_in_argv(self):
        payload = {
            "title": "Oynatma",
            "entries": [
                {"id": "a", "title": "A", "url": "https://www.youtube.com/watch?v=a"},
                {"id": "b", "title": "B", "url": "https://www.youtube.com/watch?v=b"},
            ],
        }
        captured = {}

        def fake_run(cmd, **kwargs):
            _capture_header_config(cmd, captured)
            self.assertEqual(kwargs["timeout"], 60)
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(payload),
                stderr="",
            )

        with (
            mock.patch("core.ytdlp.validate_url"),
            mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
            mock.patch("core.ytdlp.subprocess.run", side_effect=fake_run),
        ):
            result = extract_playlist_info(
                "https://example.test/playlist",
                referer="https://ref.test/watch?token=REF_SECRET",
            )
        self.assertTrue(result["is_playlist"])
        self.assertNotIn("REF_SECRET", " ".join(captured["cmd"]))
        self.assertIn("--config-locations", captured["cmd"])
        self.assertIn(
            "Referer:https://ref.test/watch?token=REF_SECRET",
            captured["config_text"],
        )
        self.assertEqual(captured["config_mode"], 0o600)
        self.assertFalse(os.path.exists(captured["config_path"]))
        self.assertIn("http://127.0.0.1:45678", captured["cmd"])

    def test_analyze_hides_referer_and_proxy_credentials_in_argv(self):
        task = SimpleNamespace(
            id="task-analyze",
            url="https://www.youtube.com/watch?v=abc",
            title="Demo",
            referer="https://ref.test/watch?token=REF_SECRET",
            kind="page",
            quality="best",
        )
        config = SimpleNamespace(
            download_dir=Path(self.tempdir.name),
            get=lambda key, default=None: {
                "cookies_browser": "none",
                "cookies_file": "",
                "proxy": "http://user:PROXYSECRET@127.0.0.1:8888",
                "ssl_verify": False,
                "allow_remote_components": True,
                "allow_local_network": False,
            }.get(key, default),
        )
        downloader = YtDlpDownloader(task, config, lambda *_: None, lambda *_: None)
        captured = {}
        metadata = {
            "title": "Demo",
            "duration": 12,
            "extractor_key": "Youtube",
            "id": "abc",
            "webpage_url": task.url,
        }

        def fake_run(cmd, **kwargs):
            _capture_header_config(cmd, captured)
            return SimpleNamespace(
                returncode=0, stdout=json.dumps(metadata), stderr=""
            )

        with (
            mock.patch("core.ytdlp.validate_url"),
            mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
            mock.patch("core.ytdlp.subprocess.run", side_effect=fake_run),
        ):
            result = downloader.analyze()
        self.assertEqual(result["title"], "Demo")
        joined = " ".join(captured["cmd"])
        self.assertNotIn("REF_SECRET", joined)
        self.assertNotIn("PROXYSECRET", joined)
        self.assertIn("--config-locations", captured["cmd"])
        self.assertIn("--proxy", captured["cmd"])
        self.assertEqual(
            captured["cmd"][captured["cmd"].index("--proxy") + 1],
            "http://127.0.0.1:45678",
        )
        # SSL doğrulaması kapalıyken uzak bileşenler etkinleştirilmez.
        self.assertIn("--no-check-certificates", captured["cmd"])
        self.assertNotIn("--remote-components", captured["cmd"])
        self.assertEqual(captured["config_mode"], 0o600)
        self.assertIn(
            "Referer:https://ref.test/watch?token=REF_SECRET",
            captured["config_text"],
        )
        self.assertFalse(os.path.exists(captured["config_path"]))
        guard = _FakeGuardProxy.instances[-1]
        self.assertEqual(
            guard.kwargs["upstream_proxy"],
            "http://user:PROXYSECRET@127.0.0.1:8888",
        )
        self.assertFalse(guard.kwargs["ssl_verify"])
        self.assertFalse(guard.kwargs["enable_mitm"])

    def test_download_command_keeps_cookie_referer_and_proxy_secrets_out(self):
        cookie_path = Path(self.tempdir.name) / "cookies.txt"
        cookie_path.write_text(
            "# Netscape HTTP Cookie File\n"
            ".youtube.com\tTRUE\t/\tTRUE\t0\tsid\tCOOKIE_SECRET\n",
            encoding="utf-8",
        )
        os.chmod(cookie_path, 0o600)
        task = SimpleNamespace(
            id="task-download",
            url="https://www.youtube.com/watch?v=abc",
            title="Demo",
            referer="https://ref.test/watch?token=REF_SECRET",
            kind="page",
            quality="best",
        )
        config = SimpleNamespace(
            download_dir=Path(self.tempdir.name),
            get=lambda key, default=None: {
                "download_dir": self.tempdir.name,
                "cookies_browser": "none",
                "cookies_file": str(cookie_path),
                "proxy": "http://user:PROXYSECRET@127.0.0.1:8888",
                "ssl_verify": True,
                "allow_remote_components": False,
                "allow_local_network": False,
                "speed_limit_kbps": 0,
                "connections": 4,
                "download_subtitles": False,
            }.get(key, default),
        )
        downloader = YtDlpDownloader(task, config, lambda *_: None, lambda *_: None)
        downloader._guard_proxy = _FakeGuardProxy(
            upstream_proxy="http://user:PROXYSECRET@127.0.0.1:8888"
        )
        captured = {}
        with (
            mock.patch("core.ytdlp.PARTS_DIR", Path(self.tempdir.name) / "parts"),
            mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]),
            downloader._header_config() as header_args,
        ):
            cmd = downloader._build_download_command(header_args)
            _capture_header_config(cmd, captured)
        self.assertTrue(captured["config_text"])
        joined = " ".join(cmd)
        self.assertNotIn("COOKIE_SECRET", joined)
        self.assertNotIn("REF_SECRET", joined)
        self.assertNotIn("PROXYSECRET", joined)
        self.assertNotIn("Referer:", joined)
        cookie_index = cmd.index("--cookies")
        self.assertEqual(cmd[cookie_index + 1], str(cookie_path))
        self.assertEqual(
            cmd[cmd.index("--proxy") + 1],
            "http://127.0.0.1:45678",
        )
        self.assertEqual(captured["config_mode"], 0o600)
        self.assertIn(
            "Referer:https://ref.test/watch?token=REF_SECRET",
            captured["config_text"],
        )
        self.assertNotIn("COOKIE_SECRET", captured["config_text"])
        self.assertFalse(os.path.exists(captured["config_path"]))
        self.assertNotIn("--remote-components", cmd)


def _config_for(directory, values=None):
    data = {
        "download_dir": str(directory),
        "cookies_browser": "none",
        "cookies_file": "",
        "proxy": "",
        "ssl_verify": True,
        "allow_remote_components": False,
        "allow_local_network": True,
        "speed_limit_kbps": 0,
        "connections": 4,
        "download_subtitles": False,
        "subtitle_langs": "tr,en",
        "verify_integrity": True,
    }
    if values:
        data.update(values)
    return SimpleNamespace(
        download_dir=Path(data["download_dir"]),
        get=lambda key, default=None: data.get(key, default),
    )


def _task(url="https://www.youtube.com/watch?v=abc", **overrides):
    base = {
        "id": "ytdlp-task",
        "url": url,
        "title": "Demo",
        "referer": "",
        "kind": "page",
        "quality": "best",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class YoutubeArgsTests(unittest.TestCase):
    def test_ssl_verify_args_only_disable_when_explicitly_off(self):
        self.assertEqual(ssl_verify_args(SimpleNamespace(get=lambda _k, d=None: True)), [])
        self.assertEqual(ssl_verify_args(SimpleNamespace(get=lambda _k, d=None: False)), ["--no-check-certificates"])
        self.assertEqual(ssl_verify_args(None), [])
        broken = SimpleNamespace(get=mock.Mock(side_effect=RuntimeError("bozuk")))
        self.assertEqual(ssl_verify_args(broken), [])

    def test_youtube_extra_args_requires_both_permission_and_ssl(self):
        url = "https://www.youtube.com/watch?v=abc"
        self.assertEqual(youtube_extra_args("https://site.test/v", allow_remote_components=True, ssl_verify=True), [])
        self.assertEqual(youtube_extra_args(url), [])
        enabled = _config_for(".", {"allow_remote_components": True, "ssl_verify": True})
        self.assertEqual(youtube_extra_args(url, enabled), ["--remote-components", "ejs:github"])
        no_ssl = _config_for(".", {"allow_remote_components": True, "ssl_verify": False})
        self.assertEqual(youtube_extra_args(url, no_ssl), [])
        string_true = _config_for(".", {"allow_remote_components": "true", "ssl_verify": "1"})
        self.assertEqual(youtube_extra_args(url, string_true), ["--remote-components", "ejs:github"])
        explicit = _config_for(".", {"allow_remote_components": False, "ssl_verify": True})
        self.assertEqual(
            youtube_extra_args(url, explicit, allow_remote_components=True, ssl_verify=True),
            ["--remote-components", "ejs:github"],
        )


class ExtractPlaylistAdditionalTests(unittest.TestCase):
    def test_private_playlist_url_is_blocked_without_subprocess(self):
        with mock.patch("core.ytdlp.subprocess.run") as run:
            self.assertIsNone(extract_playlist_info("http://127.0.0.1/playlist"))
        run.assert_not_called()

    def test_playlist_entries_cookies_and_remote_components(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cookie = root / "cookies.txt"
            cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            os.chmod(cookie, 0o600)
            payload = {
                "title": "Liste",
                "entries": [
                    {"id": "v1", "title": "Bir", "url": "https://www.youtube.com/watch?v=v1", "duration": 12},
                    "bozuk-girdi",
                    {"id": "v2", "title": "", "url": "https://www.youtube.com/watch?v=v2", "duration": -4},
                    {"id": "v3", "title": "Üç", "url": "https://www.youtube.com/watch?v=v3", "duration": "x"},
                ],
            }
            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = list(cmd)
                captured["kwargs"] = kwargs
                return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

            with (
                mock.patch("core.ytdlp.validate_url"),
                mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
                mock.patch("core.ytdlp.subprocess.run", side_effect=fake_run),
            ):
                result = extract_playlist_info(
                    "https://www.youtube.com/playlist?list=abc",
                    cookies_file=str(cookie),
                    proxy="http://user:pass@127.0.0.1:8888",
                    ssl_verify=True,
                    allow_remote_components=True,
                    allow_local_network=True,
                )
            self.assertTrue(result["is_playlist"])
            self.assertEqual(result["title"], "Liste")
            self.assertEqual([item["id"] for item in result["items"]], ["v1", "v2", "v3"])
            self.assertEqual(result["items"][0]["duration"], 12)
            self.assertEqual(result["items"][1]["title"], "Video")
            self.assertEqual(result["items"][1]["duration"], 0)
            self.assertEqual(result["items"][2]["duration"], 0)
            cmd = captured["cmd"]
            self.assertIn("--cookies", cmd)
            self.assertEqual(cmd[cmd.index("--cookies") + 1], str(cookie))
            self.assertIn("--remote-components", cmd)
            guard = _FakeGuardProxy.instances[-1]
            self.assertEqual(guard.kwargs["upstream_proxy"], "http://user:pass@127.0.0.1:8888")
            self.assertTrue(guard.kwargs["allow_private"])
            self.assertTrue(guard.kwargs["ssl_verify"])
            self.assertEqual(captured["kwargs"]["timeout"], 60)

            # Tarayıcı çerezi ve SSL kapalı seçenekleri komuta yansır.
            class EmptyResult:
                returncode = 0
                stdout = json.dumps({"entries": []})
                stderr = ""

            with (
                mock.patch("core.ytdlp.validate_url"),
                mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
                mock.patch("core.ytdlp.subprocess.run", return_value=EmptyResult()) as run,
            ):
                self.assertIsNone(
                    extract_playlist_info(
                        "https://www.youtube.com/playlist?list=abc",
                        cookies_browser="firefox",
                        ssl_verify=False,
                    )
                )
            browser_cmd = run.call_args.args[0]
            self.assertIn("--cookies-from-browser", browser_cmd)
            self.assertEqual(browser_cmd[browser_cmd.index("--cookies-from-browser") + 1], "firefox")
            self.assertIn("--no-check-certificates", browser_cmd)
            self.assertNotIn("--remote-components", browser_cmd)

    def test_playlist_failures_and_exceptions_return_none(self):
        cases = [
            SimpleNamespace(returncode=1, stdout="", stderr="hata"),
            SimpleNamespace(returncode=0, stdout="gecersiz json", stderr=""),
            SimpleNamespace(returncode=0, stdout=json.dumps(["liste"]), stderr=""),
            SimpleNamespace(returncode=0, stdout=json.dumps({"entries": ["x"]}), stderr=""),
            SimpleNamespace(returncode=0, stdout=json.dumps({"entries": [{"id": "a"}]}), stderr=""),
        ]
        for result in cases:
            with (
                mock.patch("core.ytdlp.validate_url"),
                mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
                mock.patch("core.ytdlp.subprocess.run", return_value=result),
            ):
                self.assertIsNone(
                    extract_playlist_info(
                        "https://www.youtube.com/playlist?list=abc",
                        allow_local_network=True,
                    )
                )
        with (
            mock.patch("core.ytdlp.validate_url"),
            mock.patch("core.ytdlp.GuardProxy", _FakeGuardProxy),
            mock.patch("core.ytdlp.subprocess.run", side_effect=OSError("yok")),
        ):
            self.assertIsNone(
                extract_playlist_info(
                    "https://www.youtube.com/playlist?list=abc",
                    allow_local_network=True,
                )
            )


class _BrokenGuardProxy(_FakeGuardProxy):
    def start(self):
        raise GuardProxyError("proxy başlamadı")


@contextmanager
def _analyze_env(proxy_cls=_FakeGuardProxy, **run_kwargs):
    with (
        mock.patch("core.ytdlp.validate_url"),
        mock.patch("core.ytdlp.GuardProxy", proxy_cls),
        mock.patch("core.ytdlp.subprocess.run", **run_kwargs) as run,
    ):
        yield run


class YtDlpAnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        patcher = mock.patch("core.ytdlp.PARTS_DIR", self.root / "parts")
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_downloader(self, values=None, task=None):
        metadata = []
        logs = []
        statuses = []
        downloader = YtDlpDownloader(
            task or _task(),
            _config_for(self.root, values),
            lambda *_args: None,
            lambda *args: statuses.append(args),
            log_cb=lambda line: logs.append(line),
            metadata_cb=lambda meta: metadata.append(meta),
        )
        return downloader, metadata, logs, statuses

    def test_validate_target_blocks_private_when_not_allowed(self):
        downloader, *_ = self.make_downloader(
            {"allow_local_network": False},
            task=_task(url="http://127.0.0.1/video.mp4"),
        )
        with self.assertRaises(DownloadError) as raised:
            downloader._validate_target()
        self.assertEqual(raised.exception.code, "blocked_url")

    def test_analyze_handles_timeout_oserror_guard_error_and_nonzero_exit(self):
        timeout_downloader, *_ = self.make_downloader()
        with _analyze_env(side_effect=subprocess.TimeoutExpired("yt-dlp", 150)):
            with self.assertRaises(TransientDownloadError) as raised:
                timeout_downloader.analyze()
        self.assertEqual(raised.exception.code, "analyze_timeout")

        os_downloader, *_ = self.make_downloader()
        with _analyze_env(side_effect=OSError("çalıştırılamadı")):
            with self.assertRaises(DownloadError):
                os_downloader.analyze()

        guard_downloader, *_ = self.make_downloader()
        with _analyze_env(proxy_cls=_BrokenGuardProxy, return_value=SimpleNamespace(returncode=0, stdout="{}", stderr="")):
            with self.assertRaises(DownloadError) as raised:
                guard_downloader.analyze()
        self.assertIn("proxy başlamadı", str(raised.exception))

        failed_downloader, *_ = self.make_downloader()
        result = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="ERROR: This video is not available",
        )
        with _analyze_env(return_value=result):
            with self.assertRaises(PermanentDownloadError) as raised:
                failed_downloader.analyze()
        self.assertIn("This video is not available", str(raised.exception))
        self.assertIn(t("ytdlp.youtube_unavailable_hint"), str(raised.exception))

    def test_analyze_parses_prefixed_json_live_and_generic_opaque_title(self):
        downloader, metadata, logs, _ = self.make_downloader(
            task=_task(title="Kullanıcı Başlığı", url="https://site.test/watch/x")
        )
        info = {
            "title": "A" * 120,
            "extractor_key": "generic",
            "id": "vid1",
            "duration": 0,
            "is_live": True,
            "height": 720,
            "webpage_url": "https://site.test/watch/x",
        }
        result = SimpleNamespace(
            returncode=0,
            stdout="WARNING: uyarı\n" + json.dumps(info),
            stderr="",
        )
        with _analyze_env(return_value=result):
            parsed = downloader.analyze()
        self.assertEqual(parsed["title"], "Kullanıcı Başlığı")
        self.assertTrue(parsed["live"])
        self.assertEqual(parsed["format_note"], "720p")
        self.assertEqual(parsed["extractor"], "generic")
        self.assertEqual(metadata, [parsed])
        self.assertTrue(any("Kullanıcı Başlığı" in line for line in logs))

    def test_analyze_selects_first_playlist_entry(self):
        downloader, metadata, *_ = self.make_downloader()
        info = {
            "entries": [
                {"id": "first", "title": "İlk", "extractor_key": "Youtube", "duration": 5},
                {"id": "second", "title": "İkinci"},
            ]
        }
        with _analyze_env(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(info), stderr="")):
            parsed = downloader.analyze()
        self.assertEqual(parsed["id"], "first")
        self.assertEqual(parsed["title"], "İlk")
        self.assertEqual(downloader._playlist_items, 1)
        self.assertEqual(len(metadata), 1)

    def test_analyze_rejects_drm_empty_invalid_and_unexpected_payloads(self):
        cases = [
            (
                SimpleNamespace(returncode=0, stdout=json.dumps({"_has_drm": True}), stderr=""),
                DrmProtectedError,
                None,
            ),
            (
                SimpleNamespace(returncode=0, stdout="", stderr=""),
                DownloadError,
                "empty_analyze_output",
            ),
            (
                SimpleNamespace(returncode=0, stdout="sadece metin", stderr=""),
                DownloadError,
                None,
            ),
            (
                SimpleNamespace(returncode=0, stdout=json.dumps(["liste"]), stderr=""),
                DownloadError,
                None,
            ),
            (
                SimpleNamespace(returncode=0, stdout=json.dumps({"entries": ["bozuk"]}), stderr=""),
                DownloadError,
                None,
            ),
        ]
        for result, expected, code in cases:
            downloader, *_ = self.make_downloader()
            with _analyze_env(return_value=result):
                with self.assertRaises(expected) as raised:
                    downloader.analyze()
            if code is not None:
                self.assertEqual(raised.exception.code, code)

    def test_build_command_covers_audio_video_subtitles_limit_cookies_and_playlist(self):
        cookie = self.root / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        os.chmod(cookie, 0o600)
        downloader, *_ = self.make_downloader(
            {
                "connections": 100,
                "speed_limit_kbps": 500,
                "download_subtitles": True,
                "subtitle_langs": "tr,de",
                "allow_remote_components": True,
                "ssl_verify": True,
                "cookies_file": str(cookie),
            },
            task=_task(kind="hls", title="Başlık: Deneme?", url="https://www.youtube.com/watch?v=abc"),
        )
        downloader.audio_only = True
        downloader._playlist_items = 3
        with mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]):
            cmd = downloader._build_download_command()
        self.assertEqual(cmd[cmd.index("--format") + 1], "ba[ext=m4a]/ba/b")
        self.assertEqual(cmd[cmd.index("--limit-rate") + 1], "500K")
        self.assertEqual(cmd[cmd.index("--concurrent-fragments") + 1], "8")
        self.assertEqual(cmd[cmd.index("--playlist-items") + 1], "3")
        self.assertEqual(cmd[cmd.index("--cookies") + 1], str(cookie))
        template = cmd[cmd.index("--output") + 1]
        self.assertTrue(template.endswith(".audio.%(ext)s"))
        self.assertNotIn("?", Path(template).name)
        self.assertIn("--remote-components", cmd)
        self.assertEqual(cmd[cmd.index("--remote-components") + 1], "ejs:github")

        video_downloader, *_ = self.make_downloader(
            {"ssl_verify": False, "allow_remote_components": True},
            task=_task(kind="direct", title="Video Başlığı"),
        )
        video_downloader.video_only = True
        with mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]):
            video_cmd = video_downloader._build_download_command()
        self.assertEqual(video_cmd[video_cmd.index("--format") + 1], "bv*/b")
        self.assertTrue(video_cmd[video_cmd.index("--output") + 1].endswith(".video.%(ext)s"))
        self.assertIn("--no-check-certificates", video_cmd)
        self.assertNotIn("--remote-components", video_cmd)

        regular, *_ = self.make_downloader(
            {"download_subtitles": True, "subtitle_langs": "tr,en"},
            task=_task(quality="best"),
        )
        with mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]):
            regular_cmd = regular._build_download_command()
        self.assertIn("--merge-output-format", regular_cmd)
        self.assertIn("--write-subs", regular_cmd)
        self.assertIn("--write-auto-subs", regular_cmd)
        self.assertEqual(regular_cmd[regular_cmd.index("--sub-langs") + 1], "tr,en")
        self.assertIn("--embed-subs", regular_cmd)

        audio_quality, *_ = self.make_downloader(task=_task(quality="audio"))
        with mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]):
            audio_cmd = audio_quality._build_download_command()
        self.assertEqual(audio_cmd[audio_cmd.index("--format") + 1], "ba[ext=m4a]/ba/b")
        self.assertIn("--extract-audio", audio_cmd)
        self.assertEqual(audio_cmd[audio_cmd.index("--audio-format") + 1], "mp3")
        self.assertEqual(audio_cmd[audio_cmd.index("--audio-quality") + 1], "0")

        browser, *_ = self.make_downloader({"cookies_browser": "firefox"})
        self.assertEqual(browser._cookies_args(), ["--cookies-from-browser", "firefox"])
        none, *_ = self.make_downloader({"cookies_browser": "none"})
        self.assertEqual(none._cookies_args(), [])

    def test_handle_line_updates_progress_status_logs_and_tail(self):
        progress = []
        statuses = []
        logs = []
        downloader = YtDlpDownloader(
            _task(),
            _config_for(self.root),
            lambda *args: progress.append(args),
            lambda *args: statuses.append(args),
            log_cb=lambda line: logs.append(line),
        )
        downloader._handle_line("")
        downloader._handle_line("@@VA_PROGRESS@@ 50.0%|1.5MiB/s|00:10|100|200|200")
        self.assertEqual(progress[-1][0], 100)
        self.assertEqual(progress[-1][1], 200)
        self.assertAlmostEqual(progress[-1][2], 50.0, places=1)
        self.assertEqual(progress[-1][4], 10)
        downloader._handle_line("@@VA_FINAL@@\"/tmp/son.mp4\"")
        self.assertEqual(downloader._final_hint, "/tmp/son.mp4")
        downloader._handle_line("[download] Destination: /tmp/parca.mp4")
        self.assertIn("/tmp/parca.mp4", downloader._dest_paths)
        self.assertEqual(statuses[-1][0], "downloading")
        downloader._handle_line("[download] /tmp/parca.mp4 has already been downloaded")
        self.assertEqual(statuses[-1][0], "processing")
        self.assertEqual(statuses[-1][1], t("task.detail.already_downloaded"))
        downloader._handle_line('[Merger] Merging formats into "/tmp/birlesik.mp4"')
        self.assertEqual(downloader._final_hint, "/tmp/birlesik.mp4")
        downloader._handle_line("ERROR: bir hata")
        downloader._handle_line("WARNING: dikkat")
        downloader._handle_line("[download] 100% of 10MiB in 00:01")
        self.assertTrue(any("100%" in line for line in logs))
        self.assertIn("ERROR: bir hata", logs)
        self.assertIn("WARNING: dikkat", logs)
        for index in range(70):
            downloader._handle_line(f"satır {index}")
        self.assertEqual(len(downloader._tail), 60)
        self.assertEqual(downloader._tail[0], "satır 10")
        self.assertEqual(downloader._tail[-1], "satır 69")

    def test_read_final_path_tries_final_file_hint_destinations_and_scan(self):
        out = self.root / "out"
        out.mkdir()
        first = out / "first.mp4"
        first.write_bytes(b"a")
        second = out / "second.mp4"
        second.write_bytes(b"b")
        third = out / "third.mp4"
        third.write_bytes(b"c")
        downloader, *_ = self.make_downloader()
        downloader.config.download_dir = out
        downloader.part_dir.mkdir(parents=True, exist_ok=True)
        downloader.final_file.write_text(str(first) + "\n", encoding="utf-8")
        self.assertEqual(downloader._read_final_path(), str(first))
        downloader.final_file.write_text(str(out / "yok.mp4"), encoding="utf-8")
        self.assertEqual(downloader._read_final_path(), "")
        downloader._final_hint = str(second)
        self.assertEqual(downloader._read_final_path(), str(second))
        downloader._final_hint = ""
        downloader._dest_paths = [str(out / "yok2.mp4"), str(third)]
        self.assertEqual(downloader._read_final_path(), str(third))
        downloader._dest_paths = []
        scanned = out / "Video [vid99].mp4"
        scanned.write_bytes(b"d")
        downloader._video_id = "vid99"
        downloader._start_time = time.time() - 1
        self.assertEqual(downloader._read_final_path(), str(scanned))
        downloader._video_id = ""
        self.assertEqual(downloader._read_final_path(), "")

        audio, *_ = self.make_downloader()
        audio.audio_only = True
        audio.config.download_dir = out
        audio.part_dir.mkdir(parents=True, exist_ok=True)
        audio.final_file.write_text("", encoding="utf-8")
        audio_file = out / "Ses [ses1].audio.mp3"
        audio_file.write_bytes(b"x")
        audio._video_id = "ses1"
        audio._start_time = time.time() - 1
        self.assertEqual(audio._read_final_path(), str(audio_file))

    def test_cleanup_removes_partial_files_and_respects_cancel_state(self):
        out = self.root / "out"
        out.mkdir()
        downloader, *_ = self.make_downloader()
        destination = out / "video.mp4"
        destination.write_bytes(b"veri")
        part = Path(str(destination) + ".part")
        part.write_bytes(b"x")
        ytdl = Path(str(destination) + ".ytdl")
        ytdl.write_bytes(b"x")
        extra = out / "video.extra.part1"
        extra.write_bytes(b"x")
        downloader.part_dir.mkdir(parents=True, exist_ok=True)
        (downloader.part_dir / "final_path.txt").write_text("x", encoding="utf-8")
        downloader._dest_paths = [str(destination)]
        downloader.cleanup()
        self.assertTrue(destination.exists())
        self.assertFalse(part.exists())
        self.assertFalse(ytdl.exists())
        self.assertFalse(extra.exists())
        self.assertFalse(downloader.part_dir.exists())

        canceled_destination = out / "cancel.mp4"
        canceled_destination.write_bytes(b"veri")
        downloader._dest_paths = [str(canceled_destination)]
        downloader.cancel_event.set()
        downloader.cleanup()
        self.assertFalse(canceled_destination.exists())


class FakeProc:
    def __init__(self, lines=(), returncode=0):
        self.stdout = iter(list(lines))
        self._returncode = returncode
        self.terminated = False
        self.killed = False

    def poll(self):
        return None

    def wait(self, timeout=None):
        return self._returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def _join_killer_threads(timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = [
            thread
            for thread in threading.enumerate()
            if thread.name == "videoavci-ytdlp-killer" and thread.is_alive()
        ]
        if not alive:
            return
        for thread in alive:
            thread.join(timeout=0.05)


@contextmanager
def _download_env(proc=None, popen_side_effect=None, proxy_cls=_FakeGuardProxy):
    popen_kwargs = (
        {"return_value": proc}
        if proc is not None
        else {"side_effect": popen_side_effect}
    )
    with (
        mock.patch("core.ytdlp.validate_url"),
        mock.patch("core.ytdlp.GuardProxy", proxy_cls),
        mock.patch("core.ytdlp.ytdlp_ffmpeg_args", return_value=[]),
        mock.patch("core.ytdlp.subprocess.Popen", **popen_kwargs) as popen,
    ):
        yield popen


class YtDlpDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.out = self.root / "out"
        self.out.mkdir()
        patcher = mock.patch("core.ytdlp.PARTS_DIR", self.root / "parts")
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_downloader(self, values=None, task=None):
        statuses = []
        logs = []
        downloader = YtDlpDownloader(
            task or _task(),
            _config_for(self.root, values),
            lambda *_args: None,
            lambda *args: statuses.append(args),
            log_cb=lambda line: logs.append(line),
        )
        return downloader, statuses, logs

    def test_download_success_streams_output_and_returns_final_file(self):
        downloader, statuses, logs = self.make_downloader(
            task=_task(referer="https://ref.test/watch?token=GIZLI")
        )
        final_file = self.out / "video.mp4"
        final_file.write_bytes(b"video")
        proc = FakeProc(
            [
                "@@VA_PROGRESS@@ 50.0%|1.0MiB/s|00:01|5|10|10",
                f"@@VA_FINAL@@{final_file}",
            ],
            returncode=0,
        )
        with _download_env(proc=proc) as popen:
            result = downloader.download()
        self.assertEqual(result, str(final_file))
        self.assertEqual(statuses[-1][0], "completed")
        self.assertEqual(statuses[-1][1], t("task.status.completed"))
        kwargs = popen.call_args.kwargs
        self.assertTrue(kwargs["start_new_session"])
        env = kwargs["env"]
        self.assertNotIn("http_proxy", env)
        self.assertNotIn("HTTP_PROXY", env)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[-1], downloader.task.url)
        self.assertNotIn("GIZLI", " ".join(cmd))
        self.assertIsNone(downloader._proc)
        self.assertTrue(any("Video bilgisi" in line or "İndirme" in line for line in logs))

    def test_download_spawn_failure_nonzero_missing_final_and_guard_error(self):
        downloader, *_ = self.make_downloader()
        with _download_env(popen_side_effect=OSError("başlatılamadı")):
            with self.assertRaises(DownloadError) as raised:
                downloader.download()
        self.assertIn("başlatılamadı", str(raised.exception))

        failed, *_ = self.make_downloader()
        with _download_env(proc=FakeProc(["ERROR: bir hata"], returncode=1)):
            with self.assertRaises(DownloadError) as raised:
                failed.download()
        self.assertIn("bir hata", str(raised.exception))

        missing, *_ = self.make_downloader()
        with _download_env(proc=FakeProc([], returncode=0)):
            with self.assertRaises(DownloadError) as raised:
                missing.download()
        self.assertEqual(raised.exception.code, "final_path_missing")

        guarded, *_ = self.make_downloader()
        with _download_env(proxy_cls=_BrokenGuardProxy, proc=FakeProc()):
            with self.assertRaises(DownloadError) as raised:
                guarded.download()
        self.assertIn("proxy başlamadı", str(raised.exception))

    def test_download_cancel_and_pause_terminate_and_raise(self):
        for event_name, expected in (
            ("cancel_event", DownloadCanceled),
            ("pause_event", DownloadPaused),
        ):
            downloader, *_ = self.make_downloader(
                task=_task(id=f"yt-{event_name}")
            )
            proc = FakeProc(["satır"], returncode=0)
            getattr(downloader, event_name).set()
            with _download_env(proc=proc):
                with self.assertRaises(expected):
                    downloader.download()
            self.assertTrue(proc.terminated)
            _join_killer_threads()
            downloader.cleanup()

    def test_terminate_kills_when_wait_times_out_and_skips_finished(self):
        downloader, *_ = self.make_downloader()
        finished = mock.Mock()
        finished.poll.return_value = 0
        downloader._proc = finished
        downloader._terminate()
        finished.terminate.assert_not_called()

        running = mock.Mock()
        running.poll.return_value = None
        running.wait.side_effect = subprocess.TimeoutExpired("yt-dlp", 4)
        downloader._proc = running
        downloader._terminate()
        _join_killer_threads()
        running.terminate.assert_called_once_with()
        running.kill.assert_called_once_with()
        downloader._proc = None

    def test_run_calls_analyze_then_download(self):
        downloader, *_ = self.make_downloader()
        downloader.analyze = mock.Mock(return_value={"title": "Demo"})
        downloader.download = mock.Mock(return_value="/tmp/video.mp4")
        self.assertEqual(downloader.run(), "/tmp/video.mp4")
        downloader.analyze.assert_called_once_with()
        downloader.download.assert_called_once_with()
        downloader.pause_event.set()
        downloader.analyze.reset_mock()
        downloader.download.reset_mock()
        with self.assertRaises(DownloadPaused):
            downloader.run()


if __name__ == "__main__":
    unittest.main()
