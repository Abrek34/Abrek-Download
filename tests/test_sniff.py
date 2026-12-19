"""HTML/JS medya bağlantısı tarama ve HLS master ayrıştırma testleri."""

from __future__ import annotations

import os
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from requests import Request

os.environ["ABREK_LANG"] = "tr"

from core.sniff import (
    DownloadCandidate,
    SniffedStream,
    build_download_candidates,
    fetch_hls_candidates,
    create_session,
    parse_dash_manifest,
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


class SniffPrivateTargetFilterTests(unittest.TestCase):
    def test_sniff_text_filters_private_targets_by_default(self):
        html = """
        <video src="http://127.0.0.1/secret.mp4"></video>
        <script>
          var a = "http://localhost/private.m3u8";
          var b = "http://192.168.1.20/lan.mp4";
          var c = "https://cdn.test/public.mp4";
        </script>
        """
        streams = sniff_text(html, "https://site.test/watch")
        self.assertEqual([item.url for item in streams], ["https://cdn.test/public.mp4"])
        allowed = sniff_text(
            html, "https://site.test/watch", allow_private=True
        )
        urls = {item.url for item in allowed}
        self.assertIn("http://127.0.0.1/secret.mp4", urls)
        self.assertIn("http://localhost/private.m3u8", urls)
        self.assertIn("http://192.168.1.20/lan.mp4", urls)

    def test_parse_hls_master_filters_private_variants_and_audio(self):
        text = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Private",DEFAULT=YES,URI="http://127.0.0.1/private.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Public",URI="audio/public.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=9999999,RESOLUTION=1920x1080,CODECS="avc1.640028",AUDIO="aud"
http://10.0.0.7/secret.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720,CODECS="avc1.4d401f",AUDIO="aud"
video/720.m3u8
"""
        base = "https://cdn.test/hls/master.m3u8"
        pairs = parse_hls_master(text, base)
        self.assertTrue(pairs)
        for pair in pairs:
            for url in (pair.url, pair.audio_url):
                self.assertTrue(url.startswith("https://cdn.test/"), url)
        self.assertEqual(pairs[0].url, "https://cdn.test/hls/video/720.m3u8")
        self.assertEqual(pairs[0].audio_url, "https://cdn.test/hls/audio/public.m3u8")

        relaxed = parse_hls_master(text, base, allow_private=True)
        self.assertEqual(relaxed[0].url, "http://10.0.0.7/secret.m3u8")
        self.assertEqual(relaxed[0].audio_url, "http://127.0.0.1/private.m3u8")

    def test_parse_dash_manifest_filters_private_representations(self):
        mpd = """<?xml version="1.0"?>
        <MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
          <Period>
            <AdaptationSet mimeType="video/mp4" contentType="video">
              <Representation id="vpub" bandwidth="1000" width="1280" height="720" codecs="avc1.4d401f">
                <BaseURL>https://cdn.test/video.mp4</BaseURL>
              </Representation>
              <Representation id="vpriv" bandwidth="9999" width="1920" height="1080" codecs="avc1.640028">
                <BaseURL>http://127.0.0.1/secret.mp4</BaseURL>
              </Representation>
            </AdaptationSet>
            <AdaptationSet mimeType="audio/mp4" contentType="audio">
              <Representation id="apriv" bandwidth="256000" codecs="mp4a.40.2">
                <BaseURL>http://192.168.1.9/audio.m4a</BaseURL>
              </Representation>
            </AdaptationSet>
          </Period>
        </MPD>"""
        base = "https://cdn.test/dash/manifest.mpd"
        candidates = parse_dash_manifest(mpd, base)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].url, "https://cdn.test/video.mp4")
        self.assertEqual(candidates[0].audio_url, "")
        relaxed = parse_dash_manifest(mpd, base, allow_private=True)
        self.assertEqual(relaxed[0].url, "http://127.0.0.1/secret.mp4")
        self.assertEqual(relaxed[0].audio_url, "http://192.168.1.9/audio.m4a")

    def test_sniff_page_blocks_private_targets_without_fetch(self):
        with mock.patch("core.sniff.fetch_text") as fetch:
            self.assertEqual(sniff_page("http://127.0.0.1/watch"), [])
            fetched = sniff_page("http://127.0.0.1/master.m3u8")
        self.assertEqual(fetched, [])
        fetch.assert_not_called()

    def test_sniff_page_skips_private_iframe(self):
        page = (
            '<html><iframe src="http://127.0.0.1/embed"></iframe></html>',
            "https://site.test/watch",
            "text/html",
        )
        with mock.patch(
            "core.sniff.fetch_text", return_value=page
        ) as fetch:
            self.assertEqual(sniff_page("https://site.test/watch"), [])
        self.assertEqual(fetch.call_count, 1)

    def test_fetch_candidates_propagates_allow_local_network(self):
        master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",DEFAULT=YES,URI="http://127.0.0.1/a.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360,CODECS="avc1.4d401f",AUDIO="aud"
http://127.0.0.1/v.m3u8
"""
        denied = SimpleNamespace(get=lambda *_a: False)
        allowed = SimpleNamespace(get=lambda *_a: True)
        with mock.patch(
            "core.sniff.fetch_text",
            return_value=(master, "http://127.0.0.1/master.m3u8", "application/vnd.apple.mpegurl"),
        ):
            self.assertEqual(fetch_hls_candidates("http://127.0.0.1/master.m3u8", config=denied), [])
            pairs = fetch_hls_candidates("http://127.0.0.1/master.m3u8", config=allowed)
        self.assertEqual(pairs[0].url, "http://127.0.0.1/v.m3u8")
        self.assertEqual(pairs[0].audio_url, "http://127.0.0.1/a.m3u8")



class SniffSessionCookieTests(unittest.TestCase):
    def test_create_session_enforces_host_only_cookie_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                "cdn.example.com\tFALSE\t/\tFALSE\t0\thostonly\tHOST\n"
                ".example.com\tTRUE\t/\tFALSE\t0\tshared\tSHARED\n",
                encoding="utf-8",
            )
            values = {
                "cookies_file": str(cookie_file),
                "ssl_verify": True,
                "proxy": "",
            }
            config = SimpleNamespace(
                get=lambda key, default=None: values.get(key, default)
            )
            session = create_session(config)
            try:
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
                session.close()


if __name__ == "__main__":
    unittest.main()
