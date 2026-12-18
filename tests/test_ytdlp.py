"""yt-dlp indiricisinin son dosya çözümleme testleri."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ["ABREK_LANG"] = "tr"

from core.ytdlp import (
    YtDlpDownloader,
    _opaque_media_title,
    build_format_selector,
    playlist_entry_url,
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


if __name__ == "__main__":
    unittest.main()
