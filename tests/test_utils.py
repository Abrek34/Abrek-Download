"""Yardımcı fonksiyonlar için birim testleri."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

os.environ["ABREK_LANG"] = "tr"

from unittest import mock

from core.utils import (
    MAX_COOKIE_FILE_BYTES,
    atomic_write_json,
    clean_error,
    cookies_file_path,
    diagnose_error,
    filename_from_url,
    first_url_argument,
    free_space,
    human_duration,
    human_eta,
    human_size,
    human_speed,
    is_http_url,
    is_junk_capture_url,
    is_manifest_url,
    is_transient_error,
    is_youtube_url,
    load_cookie_jar,
    load_json,
    looks_like_playlist_url,
    new_http_session,
    normalize_url,
    parse_eta_text,
    parse_number,
    parse_percent,
    parse_retry_after,
    parse_speed,
    redact_text,
    redact_url,
    media_category,
    sanitize_filename,
    unique_path,
    url_extension,
)


class HumanFormatTests(unittest.TestCase):
    def test_human_size(self):
        self.assertEqual(human_size(0), "0 B")
        self.assertEqual(human_size(1024), "1.00 KB")
        self.assertEqual(human_size(10 * 1024 * 1024), "10.0 MB")

    def test_human_speed(self):
        self.assertEqual(human_speed(0), "—")
        self.assertEqual(human_speed(2048), "2.00 KB/s")

    def test_human_eta_and_duration(self):
        self.assertEqual(human_eta(61), "01:01")
        self.assertEqual(human_eta(3661), "01:01:01")
        self.assertEqual(human_duration(0), "")
        self.assertEqual(human_duration(3661), "1:01:01")


class UrlTests(unittest.TestCase):
    def test_normalize_url(self):
        self.assertEqual(normalize_url("example.com/video"), "https://example.com/video")
        self.assertEqual(normalize_url("//cdn.example.com/a.mp4"), "https://cdn.example.com/a.mp4")
        self.assertEqual(normalize_url(" https://x.test/a "), "https://x.test/a")

    def test_url_checks(self):
        self.assertTrue(is_http_url("https://x.test/a.mp4"))
        self.assertFalse(is_http_url("ftp://x.test/a.mp4"))
        self.assertEqual(url_extension("https://x.test/A.MP4?token=1"), ".mp4")
        self.assertTrue(is_manifest_url("https://x.test/live.m3u8?x=1"))
        self.assertFalse(is_manifest_url("https://x.test/video.mp4"))

    def test_junk_capture_urls(self):
        for url in (
            "https://hdcehennemi.com/cdn-cgi/rum?",
            "https://hotstream.club/cdn-cgi/rum?",
            "https://play.google.com/log?format=json&hasfast=true&authuser=0",
            "https://www.google-analytics.com/g/collect?v=2",
            "https://www.googletagmanager.com/gtm.js?id=GTM-1",
            "https://www.youtube.com/api/stats/watchtime?docid=abc",
            "https://www.youtube.com/ptracking?video_id=abc",
            "https://www.facebook.com/tr?id=1",
            "https://srv12.cdnimages2535.shop/hls/film.mp4/txt/sublist_aud1.txt?s=abc",
            "https://cdn.example.com/subtitles/sublist_2.txt",
            "https://cdn.example.com/film/tr.vtt",
            "https://hdfilmcehennemi.mobi/video/embed/TIJIhICXkXL/kn/",
        ):
            with self.subTest(url=url):
                self.assertTrue(is_junk_capture_url(url))
        for url in (
            "",
            "https://hotstream.club/m3u/c1IwS1Zqc2Fpa08",
            "https://cdn.example.com/video/stream.mp4",
            "https://srv12.cdnimages2535.shop/hls/film.mp4/txt/master.txt?s=abc",
            "https://hdfilmcehennemi.mobi/video/embed/clip.mp4",
            "https://example.com/drum.mp4",
            "https://example.com/playlist/master.m3u8",
            "https://example.com/rumble/video.mp4",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_junk_capture_url(url))

    def test_is_youtube_url(self):
        self.assertTrue(is_youtube_url("https://www.youtube.com/watch?v=abc"))
        self.assertTrue(is_youtube_url("https://youtu.be/abc"))
        self.assertTrue(is_youtube_url("https://music.youtube.com/watch?v=abc"))
        self.assertTrue(is_youtube_url("https://www.youtube-nocookie.com/embed/abc"))
        self.assertFalse(is_youtube_url("https://notyoutube.com/watch?v=abc"))
        self.assertFalse(is_youtube_url("https://example.com/youtube.com"))

    def test_playlist_url_detection(self):
        for url in (
            "https://www.youtube.com/watch?v=abc&list=PL123",
            "https://soundcloud.com/artist/sets/album",
            "https://vimeo.com/album/123",
            "https://example.com/playlist/123",
        ):
            with self.subTest(url=url):
                self.assertTrue(looks_like_playlist_url(url))
        for url in (
            "https://example.com/article/what-is-a-playlist",
            "https://example.com/playlist-tips",
            "https://example.com/watch?v=abc",
        ):
            with self.subTest(url=url):
                self.assertFalse(looks_like_playlist_url(url))

    def test_first_url_argument(self):
        self.assertEqual(
            first_url_argument(["--verbose", "https://x.test/a.mp4"]),
            "https://x.test/a.mp4",
        )
        self.assertEqual(
            first_url_argument(["'http://x.test/b.mp4'", "https://x.test/c.mp4"]),
            "http://x.test/b.mp4",
        )
        self.assertEqual(first_url_argument(["--help", "video.mp4"]), "")

    def test_filename_from_url(self):
        self.assertEqual(
            filename_from_url("https://x.test/video.mp4?token=1", content_type="video/mp4"),
            "video.mp4",
        )
        # Medya olmayan URL uzantısı MIME türüyle düzeltilmeli.
        self.assertEqual(
            filename_from_url("https://x.test/stream.php?token=1", content_type="video/mp4"),
            "stream.mp4",
        )
        self.assertEqual(
            filename_from_url("https://x.test/audio.php", content_type="audio/mpeg"),
            "audio.mp3",
        )
        # MIME bilgisi yoksa da medya dışı uzantı dosya adına yazılmamalı.
        self.assertEqual(
            filename_from_url("https://x.test/download.php"),
            "download.mp4",
        )
        self.assertEqual(
            filename_from_url("https://x.test/file.bin", content_type="video/webm"),
            "file.webm",
        )
        # mimetypes'in .bin/.jpe gibi önerileri medya uzantısı sayılmaz.
        self.assertEqual(
            filename_from_url("https://x.test/stream", content_type="application/octet-stream"),
            "stream.mp4",
        )
        self.assertEqual(
            filename_from_url("https://x.test/master.m3u8", content_type="application/vnd.apple.mpegurl"),
            "master.m3u8",
        )

    def test_sanitize_filename(self):
        cleaned = sanitize_filename('  a/b:c*?  ')
        self.assertNotIn("/", cleaned)
        self.assertNotIn(":", cleaned)
        self.assertNotIn("*", cleaned)


class ParseTests(unittest.TestCase):
    def test_parse_speed(self):
        self.assertAlmostEqual(parse_speed("1.5MiB/s"), 1.5 * 1024 ** 2)
        self.assertAlmostEqual(parse_speed("2.5 MB/s"), 2.5 * 1024 ** 2)
        self.assertEqual(parse_speed("unknown"), 0.0)

    def test_parse_eta(self):
        self.assertEqual(parse_eta_text("01:02:03"), 3723)
        self.assertEqual(parse_eta_text("02:03"), 123)
        self.assertEqual(parse_eta_text("N/A"), 0)

    def test_parse_number_and_percent(self):
        self.assertEqual(parse_number("1.5"), 1)
        self.assertEqual(parse_number("N/A"), 0)
        self.assertAlmostEqual(parse_percent("99.5%"), 99.5)
        self.assertEqual(parse_percent("150%"), 100.0)

    def test_clean_error(self):
        text = "WARNING: bir şey\nERROR: asıl hata\nson satır"
        self.assertEqual(clean_error(text), "asıl hata")

    def test_clean_error_shortens_long_urls_and_tokens(self):
        token = "A" * 180 + "Z"
        message = f"[generic] {token}: Unable to download webpage: HTTP Error 404"
        cleaned = clean_error(message)
        self.assertNotIn(token, cleaned)
        self.assertIn("AAAAAAAAAA…", cleaned)
        self.assertIn("HTTP Error 404", cleaned)
        url = "https://hotstream.club/m3u/" + token
        cleaned_url = clean_error(f"Error opening input file {url}")
        self.assertNotIn(token, cleaned_url)
        self.assertIn("https://hotstream.club/m3u/", cleaned_url)
        self.assertIn("…", cleaned_url)

    def test_diagnose_error_does_not_blame_ffmpeg_when_installed(self):
        with mock.patch("core.binaries.find_ffmpeg", return_value="/usr/bin/ffmpeg"):
            hint = diagnose_error(
                "Unable to download webpage: HTTP Error 404",
                "FFmpeg yedeği başarısız: geçersiz veri",
            )
        self.assertIn("Video artık bulunamıyor", hint)
        with mock.patch("core.binaries.find_ffmpeg", return_value="/usr/bin/ffmpeg"):
            hint = diagnose_error("FFmpeg başarısız: Invalid data", "")
        self.assertNotIn("ffmpeg gerekli", hint.lower())
        with mock.patch("core.binaries.find_ffmpeg", return_value=""):
            hint = diagnose_error("ffmpeg bulunamadı", "")
        self.assertIn("ffmpeg", hint.lower())

    def test_parse_retry_after(self):
        self.assertEqual(parse_retry_after("120"), 120)
        self.assertEqual(parse_retry_after("12.5"), 12)
        self.assertEqual(parse_retry_after("", default=5), 5)
        self.assertEqual(parse_retry_after("geçersiz", default=7), 7)
        moment = datetime.now(timezone.utc) + timedelta(seconds=900)
        value = format_datetime(moment, usegmt=True)
        self.assertTrue(880 <= parse_retry_after(value) <= 900)

    def test_is_transient_error(self):
        for message in (
            "Connection reset by peer",
            "HTTP 503 Service Unavailable",
            "timed out",
            "Bağlantı kesildi",
            "HTTP 429 Too Many Requests",
        ):
            with self.subTest(message=message):
                self.assertTrue(is_transient_error(message))
        for message in (
            "HTTP 404 Not Found",
            "HTTP 403 Forbidden",
            "This video is DRM protected",
            "Private video",
            "Unsupported URL",
            "certificate verify failed",
            "No space left on device",
            "",
        ):
            with self.subTest(message=message):
                self.assertFalse(is_transient_error(message))
        self.assertFalse(is_transient_error("video unavailable due to connection?"))

    def test_free_space(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertGreater(free_space(directory), 0)
            self.assertGreater(free_space(Path(directory) / "yok" / "alt"), 0)


class FileTests(unittest.TestCase):
    def test_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "nested" / "data.json"
            payload = {"başlık": "Türkçe", "sayı": 3}
            atomic_write_json(path, payload)
            self.assertEqual(load_json(path), payload)
            self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["başlık"])

    def test_unique_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            first = unique_path(directory, "video.mp4")
            first.write_text("x", encoding="utf-8")
            second = unique_path(directory, "video.mp4")
            self.assertNotEqual(first, second)
            self.assertEqual(second.name, "video (1).mp4")


class RedactionTests(unittest.TestCase):
    def test_redact_url_masks_userinfo_and_sensitive_query_params(self):
        raw = (
            "https://kullanici:sifre@cdn.test/video/master.m3u8"
            "?token=GIZLI&sig=IMZA&expires=999&id=42&hdnts=CFGIZLI#frag"
        )
        redacted = redact_url(raw)
        self.assertNotIn("kullanici", redacted)
        self.assertNotIn("sifre", redacted)
        self.assertNotIn("GIZLI", redacted)
        self.assertNotIn("IMZA", redacted)
        self.assertNotIn("999", redacted)
        self.assertNotIn("CFGIZLI", redacted)
        self.assertNotIn("#frag", redacted)
        self.assertIn("***@cdn.test", redacted)
        self.assertIn("id=42", redacted)
        self.assertIn("token=***", redacted)

    def test_redact_url_masks_common_suffixes_and_preserves_normal_urls(self):
        raw = "https://cdn.test/v.mp4?access_token=ABC&api_key=XYZ&part=1"
        redacted = redact_url(raw)
        self.assertNotIn("ABC", redacted)
        self.assertNotIn("XYZ", redacted)
        self.assertIn("part=1", redacted)
        plain = "https://cdn.test/video.mp4?quality=1080"
        self.assertEqual(redact_url(plain), plain)
        self.assertEqual(redact_url("bozuk url"), "bozuk url")

    def test_redact_url_respects_max_length(self):
        result = redact_url(
            "https://cdn.test/" + "/".join(["video"] * 20), max_length=40
        )
        self.assertLessEqual(len(result), 40)
        self.assertTrue(result.endswith("…"))

    def test_redact_url_masks_path_tokens_and_preserves_normal_segments(self):
        raw = (
            "https://cdn.test/m3u/AbCdEf1234567890"
            "/token/GIZLI123/sig/IMZA456/video.mp4"
        )
        redacted = redact_url(raw)
        self.assertNotIn("AbCdEf1234567890", redacted)
        self.assertNotIn("GIZLI123", redacted)
        self.assertNotIn("IMZA456", redacted)
        self.assertIn("/m3u/***", redacted)
        self.assertIn("/video.mp4", redacted)
        opaque = redact_url("https://cdn.test/a/" + "A1b2C3d4" * 5)
        self.assertNotIn("A1b2C3d4", opaque)
        self.assertIn("https://cdn.test/a/***", opaque)

    def test_redact_text_masks_inline_and_quoted_headers(self):
        text = (
            "headers={'Authorization': 'Bearer GIZLI1', 'Cookie': 'session=GIZLI2', "
            "'X-Abrek-Token': 'GIZLI3'} normal\n"
            "Proxy-Authorization: Basic GIZLI4\n"
        )
        redacted = redact_text(text)
        for secret in ("GIZLI1", "GIZLI2", "GIZLI3", "GIZLI4"):
            self.assertNotIn(secret, redacted)
        self.assertIn("Proxy-Authorization: ***", redacted)

    def test_redact_text_masks_embedded_urls_and_header_lines(self):
        text = (
            "Probe: https://user:pass@cdn.test/v.mp4?token=GIZLI\n"
            "Authorization: Bearer GIZLI\n"
            "Cookie: oturum=GIZLI\n"
            "X-Abrek-Token: GIZLI\n"
            "normal satır"
        )
        redacted = redact_text(text)
        self.assertNotIn("GIZLI", redacted)
        self.assertNotIn("pass", redacted)
        self.assertIn("Authorization: ***", redacted)
        self.assertIn("normal satır", redacted)


class CookieFileSecurityTests(unittest.TestCase):
    def _cookies_dir(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        return Path(tempdir.name)

    def test_cookies_file_path_accepts_regular_small_readable_file(self):
        path = self._cookies_dir() / "cookies.txt"
        path.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        os.chmod(path, 0o600)
        with self.assertNoLogs("videoavci.utils", level="WARNING"):
            self.assertEqual(cookies_file_path(str(path)), str(path))

    def test_world_readable_cookie_file_warns_without_leaking_path(self):
        directory = self._cookies_dir()
        path = directory / "secret-cookies.txt"
        path.write_text(
            "# Netscape HTTP Cookie File\n"
            "cdn.example.com\tFALSE\t/\tFALSE\t0\tsession\tTOP_SECRET\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o644)
        with self.assertLogs("videoavci.utils", level="WARNING") as logs:
            self.assertEqual(cookies_file_path(str(path)), str(path))
        text = "\n".join(logs.output)
        self.assertIn("chmod 600", text)
        self.assertIn("0644", text)
        self.assertNotIn(str(path), text)
        self.assertNotIn("secret-cookies", text)
        self.assertNotIn("TOP_SECRET", text)
        # Aynı dosya için tekrar tekrar uyarı üretilmez.
        with self.assertNoLogs("videoavci.utils", level="WARNING"):
            self.assertEqual(cookies_file_path(str(path)), str(path))

    def test_cookies_file_path_rejects_missing_oversized_and_unsafe_files(self):
        directory = self._cookies_dir()
        self.assertEqual(cookies_file_path(""), "")
        self.assertEqual(cookies_file_path(str(directory / "yok.txt")), "")
        self.assertEqual(cookies_file_path(str(directory)), "")

        oversized = directory / "big.txt"
        with oversized.open("wb") as handle:
            handle.truncate(MAX_COOKIE_FILE_BYTES + 1)
        self.assertEqual(cookies_file_path(str(oversized)), "")

        world_writable = directory / "writable.txt"
        world_writable.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        os.chmod(world_writable, 0o666)
        self.assertEqual(cookies_file_path(str(world_writable)), "")

        target = directory / "target.txt"
        target.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        link = directory / "link.txt"
        os.symlink(target, link)
        self.assertEqual(cookies_file_path(str(link)), "")

        if hasattr(os, "mkfifo"):
            fifo = directory / "cookies.fifo"
            os.mkfifo(fifo)
            self.assertEqual(cookies_file_path(str(fifo)), "")

    def test_load_cookie_jar_rejects_malformed_and_symlinked_content(self):
        directory = self._cookies_dir()
        malformed = directory / "broken.txt"
        malformed.write_text("not a netscape cookie file\n", encoding="utf-8")
        self.assertIsNone(load_cookie_jar(str(malformed)))

        broken_rows = directory / "broken-rows.txt"
        broken_rows.write_text(
            "# Netscape HTTP Cookie File\nonly-one-column\n", encoding="utf-8"
        )
        self.assertIsNone(load_cookie_jar(str(broken_rows)))

        target = directory / "valid.txt"
        target.write_text(
            "# Netscape HTTP Cookie File\n"
            "cdn.example.com\tFALSE\t/\tFALSE\t0\thostonly\tHOST\n",
            encoding="utf-8",
        )
        link = directory / "link.txt"
        os.symlink(target, link)
        self.assertIsNone(load_cookie_jar(str(link)))
        jar = load_cookie_jar(str(target))
        self.assertIsNotNone(jar)
        self.assertEqual(len(jar), 1)

    def test_strict_session_keeps_host_only_cookie_off_subdomains(self):
        from requests import Request

        directory = self._cookies_dir()
        cookie_file = directory / "cookies.txt"
        cookie_file.write_text(
            "# Netscape HTTP Cookie File\n"
            "cdn.example.com\tFALSE\t/\tFALSE\t0\thostonly\tHOST\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tshared\tSHARED\n",
            encoding="utf-8",
        )
        session = new_http_session(cookie_path=str(cookie_file))
        exact = session.prepare_request(Request("GET", "https://cdn.example.com/v.mp4"))
        self.assertIn("hostonly=HOST", exact.headers.get("Cookie", ""))
        self.assertIn("shared=SHARED", exact.headers.get("Cookie", ""))

        sub = session.prepare_request(
            Request("GET", "https://sub.cdn.example.com/v.mp4")
        )
        self.assertNotIn("hostonly", sub.headers.get("Cookie", ""))
        self.assertIn("shared=SHARED", sub.headers.get("Cookie", ""))

        other = session.prepare_request(Request("GET", "https://other.test/v.mp4"))
        self.assertNotIn("hostonly", other.headers.get("Cookie", ""))
        self.assertNotIn("shared", other.headers.get("Cookie", ""))
        self.assertNotIn("Cookie", other.headers)

        # Yönlendirme sırasında rebuild_proxies sıkı başlığı yeniden kurar.
        sub.headers["Cookie"] = "hostonly=LEAK"
        session.rebuild_proxies(sub, None)
        self.assertNotIn("hostonly", sub.headers.get("Cookie", ""))


class MediaCategoryTests(unittest.TestCase):
    def test_maps_extensions_to_categories(self):
        self.assertEqual(media_category("film.mp4"), "Video")
        self.assertEqual(media_category("https://cdn.test/a.mkv?x=1"), "Video")
        self.assertEqual(media_category("ses.mp3"), "Audio")
        self.assertEqual(media_category("resim.webp"), "Images")
        self.assertEqual(media_category("kitap.pdf"), "Documents")
        self.assertEqual(media_category("arsiv.xyz"), "Other")


if __name__ == "__main__":
    unittest.main()
