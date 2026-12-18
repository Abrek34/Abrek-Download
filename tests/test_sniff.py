"""HTML/JS medya bağlantısı tarama ve HLS master ayrıştırma testleri."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.sniff import (
    DownloadCandidate,
    SniffedStream,
    build_download_candidates,
    fetch_hls_candidates,
    parse_hls_master,
    resolve_media_url,
    sniff_page,
    sniff_text,
)

MASTER_PLAYLIST = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Turkce",DEFAULT=YES,URI="audio/tr.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",URI="audio/en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=1280x720,CODECS="avc1.4d401f",AUDIO="aud"
video/720.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080,CODECS="avc1.640028",AUDIO="aud"
video/1080.m3u8
"""


class SniffTextTests(unittest.TestCase):
    def test_extracts_escaped_relative_and_absolute_urls(self):
        html = r"""<html><body>
        <script>
        var player = {"hls":"https:\/\/cdn.example.com\/video\/master.m3u8?token=abc\u0026x=1",
                      "audio":"/media/audio.m4a"};
        var ad = 'https://ads.doubleclick.net/ad/preview.mp4';
        </script>
        <video src="/files/movie.mp4"></video>
        <source src="//cdn.example.com/hls/audio_only.m3u8">
        </body></html>"""
        streams = sniff_text(html, "https://site.example/watch/123")
        by_url = {item.url: item for item in streams}

        master = by_url["https://cdn.example.com/video/master.m3u8?token=abc&x=1"]
        self.assertEqual(master.kind, "hls")
        # /video/ dizininde olsa bile "master" adlı manifest birleşik kabul edilir.
        self.assertEqual(master.role, "")
        self.assertEqual(by_url["https://site.example/media/audio.m4a"].role, "audio")
        self.assertEqual(by_url["https://site.example/files/movie.mp4"].role, "video")
        self.assertEqual(
            by_url["https://cdn.example.com/hls/audio_only.m3u8"].role, "audio"
        )
        ad = by_url["https://ads.doubleclick.net/ad/preview.mp4"]
        self.assertLess(ad.score, master.score)
        self.assertEqual(streams[0].url, master.url)
        self.assertEqual(streams[-1].url, ad.url)

    def test_duplicate_urls_are_deduplicated(self):
        text = (
            '<a href="https://cdn.test/v.mp4">a</a>'
            '<a href="https://cdn.test/v.mp4">b</a>'
        )
        streams = sniff_text(text, "https://site.test/")
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].url, "https://cdn.test/v.mp4")

    def test_base_href_changes_resolution(self):
        text = '<base href="https://cdn.test/media/"><video src="clip.mp4"></video>'
        streams = sniff_text(text, "https://site.test/watch")
        self.assertEqual(streams[0].url, "https://cdn.test/media/clip.mp4")

    def test_invalid_and_empty_inputs(self):
        self.assertEqual(sniff_text("", "https://site.test/"), [])
        self.assertEqual(sniff_text("<p>yok</p>", "https://site.test/"), [])
        self.assertEqual(resolve_media_url("https://site.test/", "data:image/png;base64,AA"), "")
        self.assertEqual(resolve_media_url("https://site.test/", "javascript:void(0)"), "")

    def test_resolve_protocol_relative_url(self):
        self.assertEqual(
            resolve_media_url("https://site.test/page", "//cdn.test/a.m3u8"),
            "https://cdn.test/a.m3u8",
        )

    def test_generic_playlist_name_in_audio_directory_is_audio(self):
        streams = sniff_text(
            '<script>var src = "/audio/playlist.m3u8";</script>',
            "https://site.test/watch",
        )
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].role, "audio")
        self.assertEqual(streams[0].kind, "hls")

    def test_og_type_movie_does_not_create_bogus_mov_candidate(self):
        html = (
            '<meta property="og:type" content="video.movie">'
            '<meta property="og:title" content="Recep İvedik">'
        )
        self.assertEqual(
            sniff_text(html, "https://izlefilm.net/film/recep-ivedik"),
            [],
        )


class CandidateTests(unittest.TestCase):
    def test_build_candidates_pairs_audio_and_video(self):
        streams = [
            SniffedStream("https://cdn.test/video.m3u8", "hls", "video", 110),
            SniffedStream("https://cdn.test/audio.m3u8", "hls", "audio", 110),
            SniffedStream("https://cdn.test/combined.m3u8", "hls", "", 130),
        ]
        candidates = build_download_candidates(streams)
        self.assertEqual(
            candidates[0],
            DownloadCandidate("https://cdn.test/combined.m3u8", "", "hls"),
        )
        self.assertIn(
            DownloadCandidate(
                "https://cdn.test/video.m3u8",
                "https://cdn.test/audio.m3u8",
                "hls",
            ),
            candidates,
        )
        self.assertIn(
            DownloadCandidate("https://cdn.test/video.m3u8", "", "hls"),
            candidates,
        )

    def test_audio_only_mode_prefers_audio_streams(self):
        streams = [
            SniffedStream("https://cdn.test/video.mp4", "direct", "video", 20),
            SniffedStream("https://cdn.test/song.m4a", "direct", "audio", 20),
        ]
        candidates = build_download_candidates(streams, audio_only=True)
        self.assertEqual(candidates[0].url, "https://cdn.test/song.m4a")
        self.assertTrue(all(item.audio_url == "" for item in candidates))

    def test_build_candidates_ignores_invalid_streams(self):
        self.assertEqual(
            build_download_candidates(
                [
                    SniffedStream("ftp://cdn.test/a.mp4", "direct", "", 10),
                    SniffedStream("", "direct", "", 10),
                ]
            ),
            [],
        )


class HlsMasterTests(unittest.TestCase):
    def test_audio_group_pair_and_quality_limit(self):
        pairs = parse_hls_master(
            MASTER_PLAYLIST,
            "https://cdn.test/hls/master.m3u8",
            quality="720",
        )
        self.assertEqual(
            pairs[0],
            DownloadCandidate(
                "https://cdn.test/hls/video/720.m3u8",
                "https://cdn.test/hls/audio/tr.m3u8",
                "hls",
            ),
        )
        # Yedek olarak ikinci ses dili de denenebilir.
        self.assertEqual(pairs[1].audio_url, "https://cdn.test/hls/audio/en.m3u8")

    def test_best_quality_selects_highest_resolution(self):
        pairs = parse_hls_master(MASTER_PLAYLIST, "https://cdn.test/hls/master.m3u8")
        self.assertTrue(pairs[0].url.endswith("/video/1080.m3u8"))

    def test_audio_only_stream_variant_pairs_with_video(self):
        text = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360,CODECS="avc1.42c01e"
video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"
audio.m3u8
"""
        pairs = parse_hls_master(text, "https://cdn.test/master.m3u8")
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].url, "https://cdn.test/video.m3u8")
        self.assertEqual(pairs[0].audio_url, "https://cdn.test/audio.m3u8")

    def test_combined_master_returns_empty(self):
        text = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360,CODECS="avc1.42c01e,mp4a.40.2"
combined.m3u8
"""
        self.assertEqual(parse_hls_master(text, "https://cdn.test/master.m3u8"), [])

    def test_audio_quality_returns_audio_variant(self):
        candidates = parse_hls_master(
            MASTER_PLAYLIST,
            "https://cdn.test/hls/master.m3u8",
            quality="audio",
        )
        self.assertEqual(
            candidates[0],
            DownloadCandidate(
                "https://cdn.test/hls/audio/tr.m3u8",
                "",
                "hls",
            ),
        )
        self.assertEqual(
            candidates[1].url, "https://cdn.test/hls/audio/en.m3u8"
        )

    def test_audio_quality_audio_only_stream_variant(self):
        text = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360,CODECS="avc1.42c01e"
video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"
audio.m3u8
"""
        candidates = parse_hls_master(
            text,
            "https://cdn.test/master.m3u8",
            quality="audio",
        )
        self.assertEqual([item.url for item in candidates], ["https://cdn.test/audio.m3u8"])

    def test_media_playlist_and_invalid_text_return_empty(self):
        self.assertEqual(
            parse_hls_master("#EXTM3U\n#EXTINF:4,\nseg.ts\n", "https://x.test/a.m3u8"),
            [],
        )
        self.assertEqual(parse_hls_master("", "https://x.test/a.m3u8"), [])


class SniffPageTests(unittest.TestCase):
    def test_direct_manifest_url_is_returned_without_fetch(self):
        with mock.patch("core.sniff.fetch_text") as fetch:
            streams = sniff_page("https://cdn.test/master.m3u8")
        fetch.assert_not_called()
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].kind, "hls")
        self.assertEqual(streams[0].source, "direct")

    def test_invalid_url_returns_empty(self):
        self.assertEqual(sniff_page("not-a-url"), [])
        self.assertEqual(sniff_page(""), [])

    def test_html_page_follows_iframe_when_needed(self):
        pages = {
            "https://site.test/watch/1": (
                '<html><iframe src="/embed/player"></iframe></html>',
                "https://site.test/watch/1",
                "text/html",
            ),
            "https://site.test/embed/player": (
                '<script>var src="https://cdn.test/stream/master.m3u8";</script>',
                "https://site.test/embed/player",
                "text/html",
            ),
        }

        def fake_fetch(url, **_kwargs):
            return pages.get(url, ("", "", ""))

        with mock.patch("core.sniff.fetch_text", side_effect=fake_fetch):
            streams = sniff_page("https://site.test/watch/1")
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].url, "https://cdn.test/stream/master.m3u8")
        self.assertEqual(streams[0].source, "iframe")

    def test_manifest_body_returns_final_url(self):
        hls = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n"
        with mock.patch(
            "core.sniff.fetch_text",
            return_value=(hls, "https://cdn.test/redirected.m3u8", "application/vnd.apple.mpegurl"),
        ):
            streams = sniff_page("https://site.test/play")
        self.assertEqual(streams[0].url, "https://cdn.test/redirected.m3u8")
        self.assertEqual(streams[0].kind, "hls")
        self.assertEqual(streams[0].score, 140)

    def test_fetch_hls_candidates_reads_master(self):
        with mock.patch(
            "core.sniff.fetch_text",
            return_value=(MASTER_PLAYLIST, "https://cdn.test/master.m3u8", "application/vnd.apple.mpegurl"),
        ):
            pairs = fetch_hls_candidates("https://cdn.test/master.m3u8")
        self.assertTrue(pairs)
        self.assertTrue(pairs[0].url.endswith("/video/1080.m3u8"))


if __name__ == "__main__":
    unittest.main()
