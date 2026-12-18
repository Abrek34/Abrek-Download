"""Gömülü ffmpeg/ffprobe bulucu ve akış sondası testleri."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core import binaries


def completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class BinaryFinderTests(unittest.TestCase):
    def test_prefers_system_ffmpeg(self):
        with (
            mock.patch("core.binaries.shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch("core.binaries._bundled_ffmpeg") as bundled,
        ):
            self.assertEqual(binaries.find_ffmpeg(), "/usr/bin/ffmpeg")
        bundled.assert_not_called()

    def test_uses_bundled_ffmpeg_when_system_missing(self):
        with (
            mock.patch("core.binaries.shutil.which", return_value=None),
            mock.patch(
                "core.binaries._bundled_ffmpeg",
                return_value="/venv/bin/ffmpeg-linux",
            ),
        ):
            self.assertEqual(binaries.find_ffmpeg(), "/venv/bin/ffmpeg-linux")

    def test_no_ffmpeg_returns_empty(self):
        with (
            mock.patch("core.binaries.shutil.which", return_value=None),
            mock.patch("core.binaries._bundled_ffmpeg", return_value=""),
        ):
            self.assertEqual(binaries.find_ffmpeg(), "")
            self.assertEqual(binaries.find_ffprobe(), "")
            self.assertEqual(binaries.ytdlp_ffmpeg_args(), [])

    def test_ffprobe_prefers_path(self):
        with mock.patch(
            "core.binaries.shutil.which", return_value="/usr/bin/ffprobe"
        ):
            self.assertEqual(binaries.find_ffprobe(), "/usr/bin/ffprobe")

    def test_ffprobe_found_next_to_bundled_ffmpeg(self):
        with tempfile.TemporaryDirectory() as directory:
            ffmpeg = Path(directory) / "ffmpeg"
            ffprobe = Path(directory) / "ffprobe"
            ffmpeg.write_bytes(b"")
            ffprobe.write_bytes(b"")
            with (
                mock.patch("core.binaries.shutil.which", return_value=None),
                mock.patch(
                    "core.binaries._bundled_ffmpeg", return_value=str(ffmpeg)
                ),
            ):
                self.assertEqual(binaries.find_ffprobe(), str(ffprobe))

    def test_bundled_package_without_ffprobe_returns_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            ffmpeg = Path(directory) / "ffmpeg"
            ffmpeg.write_bytes(b"")
            with (
                mock.patch("core.binaries.shutil.which", return_value=None),
                mock.patch(
                    "core.binaries._bundled_ffmpeg", return_value=str(ffmpeg)
                ),
            ):
                self.assertEqual(binaries.find_ffprobe(), "")

    def test_ytdlp_ffmpeg_args_point_to_found_binary(self):
        with mock.patch(
            "core.binaries.find_ffmpeg", return_value="/opt/ffmpeg/bin/ffmpeg"
        ):
            self.assertEqual(
                binaries.ytdlp_ffmpeg_args(),
                ["--ffmpeg-location", "/opt/ffmpeg/bin/ffmpeg"],
            )


class FileProbeTests(unittest.TestCase):
    def test_ffprobe_json_reports_streams_and_resolution(self):
        payload = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "width": 640,
                        "height": 360,
                        "disposition": {"attached_pic": 0},
                    },
                    {
                        "codec_type": "video",
                        "width": 1920,
                        "height": 1080,
                        "disposition": {"attached_pic": 0},
                    },
                    {"codec_type": "audio", "codec_name": "aac"},
                ]
            }
        )
        with (
            mock.patch("core.binaries.find_ffprobe", return_value="/usr/bin/ffprobe"),
            mock.patch(
                "core.binaries.subprocess.run", return_value=completed(payload)
            ) as run,
        ):
            probe = binaries.probe_file_details("/tmp/video.mp4")
            self.assertEqual(probe.source, "ffprobe")
            self.assertTrue(probe.has_video)
            self.assertTrue(probe.has_audio)
            self.assertEqual(probe.width, 1920)
            self.assertEqual(probe.height, 1080)
            self.assertEqual(probe.heights, (1080,))
            self.assertEqual(
                binaries.probe_file_streams("/tmp/video.mp4"), (True, True)
            )
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/ffprobe")

    def test_attached_picture_is_not_video(self):
        payload = json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "width": 500,
                        "height": 500,
                        "disposition": {"attached_pic": 1},
                    },
                    {"codec_type": "audio", "codec_name": "mp3"},
                ]
            }
        )
        with (
            mock.patch("core.binaries.find_ffprobe", return_value="/usr/bin/ffprobe"),
            mock.patch("core.binaries.subprocess.run", return_value=completed(payload)),
        ):
            self.assertEqual(binaries.probe_file_streams("/tmp/song.mp3"), (False, True))

    def test_uses_ffmpeg_i_when_ffprobe_missing(self):
        stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'video.mp4':\n"
            "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 1280x720, 30 fps\n"
            "  Stream #0:1[0x2](und): Audio: aac (LC), 44100 Hz, stereo, fltp\n"
        )
        with (
            mock.patch("core.binaries.find_ffprobe", return_value=""),
            mock.patch("core.binaries.find_ffmpeg", return_value="/venv/bin/ffmpeg"),
            mock.patch(
                "core.binaries.subprocess.run",
                return_value=completed(stderr=stderr, returncode=1),
            ) as run,
        ):
            probe = binaries.probe_file_details("/tmp/video.mp4")
        self.assertIsNotNone(probe)
        self.assertEqual(probe.source, "ffmpeg")
        self.assertTrue(probe.has_video)
        self.assertTrue(probe.has_audio)
        self.assertEqual(probe.height, 720)
        self.assertEqual(run.call_args.args[0][0], "/venv/bin/ffmpeg")

    def test_ffprobe_failure_falls_back_to_ffmpeg_cli(self):
        stderr = (
            "Stream #0:0: Video: h264, yuv420p, 320x240, 25 fps\n"
            "Stream #0:1: Audio: aac, 44100 Hz, stereo\n"
        )
        with (
            mock.patch("core.binaries.find_ffprobe", return_value="/usr/bin/ffprobe"),
            mock.patch("core.binaries.find_ffmpeg", return_value="/usr/bin/ffmpeg"),
            mock.patch(
                "core.binaries.subprocess.run",
                side_effect=[
                    completed(returncode=1, stderr="ffprobe failed"),
                    completed(returncode=1, stderr=stderr),
                ],
            ) as run,
        ):
            probe = binaries.probe_file_details("/tmp/video.mp4")
        self.assertIsNotNone(probe)
        self.assertEqual(probe.source, "ffmpeg")
        self.assertEqual(probe.height, 240)
        self.assertEqual(run.call_count, 2)

    def test_ffmpeg_attached_pic_alone_is_not_video(self):
        probe = binaries._parse_ffmpeg_streams(
            "  Stream #0:0: Video: mjpeg, yuvj420p, 300x300 [SAR 1:1 DAR 1:1], "
            "90k tbr, 90k tbn, 90k tbc (attached pic)\n"
            "  Stream #0:1: Audio: mp3, 44100 Hz, stereo, fltp\n"
        )
        self.assertIsNotNone(probe)
        self.assertFalse(probe.has_video)
        self.assertTrue(probe.has_audio)

    def test_no_stream_lines_returns_none(self):
        self.assertIsNone(binaries._parse_ffmpeg_streams("Invalid data found"))
        self.assertIsNone(binaries._parse_ffmpeg_streams(""))

    def test_no_tools_returns_none(self):
        with (
            mock.patch("core.binaries.find_ffprobe", return_value=""),
            mock.patch("core.binaries.find_ffmpeg", return_value=""),
        ):
            self.assertIsNone(binaries.probe_file_details("/tmp/video.mp4"))
            self.assertIsNone(binaries.probe_file_streams("/tmp/video.mp4"))

    def test_empty_path_returns_none(self):
        self.assertIsNone(binaries.probe_file_details(""))
        self.assertIsNone(binaries.probe_file_streams(""))


if __name__ == "__main__":
    unittest.main()
