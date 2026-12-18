"""Medya algılama geliştirmeleri: DASH MPD eşleştirme ve junk filtreleme."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.sniff import (
    dash_is_drm_protected,
    fetch_dash_candidates,
    fetch_text,
    parse_dash_manifest,
    sniff_text,
)

MPD_BASE = "https://cdn.test/dash/manifest.mpd"

MPD_PLAIN = """<?xml version="1.0" encoding="UTF-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">
  <Period>
    <AdaptationSet mimeType="video/mp4" contentType="video">
      <Representation id="v720" bandwidth="1500000" width="1280" height="720" codecs="avc1.4d401f">
        <BaseURL>video_720.mp4</BaseURL>
      </Representation>
      <Representation id="v1080" bandwidth="4000000" width="1920" height="1080" codecs="avc1.640028">
        <BaseURL>video_1080.mp4</BaseURL>
      </Representation>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4" contentType="audio">
      <Representation id="a128" bandwidth="128000" codecs="mp4a.40.2">
        <BaseURL>audio_128.m4a</BaseURL>
      </Representation>
      <Representation id="a256" bandwidth="256000" codecs="mp4a.40.2">
        <BaseURL>audio_256.m4a</BaseURL>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>
"""

MPD_DRM = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/>
      <Representation id="v" bandwidth="1000" width="1280" height="720">
        <BaseURL>video.mp4</BaseURL>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>
"""

MPD_SEGMENT_TEMPLATE = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <Representation id="v" bandwidth="1000" width="1280" height="720">
        <SegmentTemplate media="seg-$Number$.m4s" initialization="init.mp4"/>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>
"""


class DashManifestTests(unittest.TestCase):
    def test_pairs_best_video_with_best_audio(self):
        candidates = parse_dash_manifest(MPD_PLAIN, MPD_BASE, quality="best")
        self.assertTrue(candidates)
        best = candidates[0]
        self.assertEqual(best.kind, "dash")
        self.assertEqual(best.url, "https://cdn.test/dash/video_1080.mp4")
        self.assertEqual(best.audio_url, "https://cdn.test/dash/audio_256.m4a")

    def test_quality_limit_selects_matching_video(self):
        candidates = parse_dash_manifest(MPD_PLAIN, MPD_BASE, quality="720")
        self.assertEqual(candidates[0].url, "https://cdn.test/dash/video_720.mp4")
        self.assertEqual(candidates[0].audio_url, "https://cdn.test/dash/audio_256.m4a")

    def test_audio_quality_returns_audio_representations(self):
        candidates = parse_dash_manifest(MPD_PLAIN, MPD_BASE, quality="audio")
        urls = [item.url for item in candidates]
        self.assertEqual(urls[0], "https://cdn.test/dash/audio_256.m4a")
        self.assertIn("https://cdn.test/dash/audio_128.m4a", urls)
        self.assertTrue(all(item.audio_url == "" for item in candidates))

    def test_base_url_inheritance_across_levels(self):
        mpd = """<?xml version="1.0"?>
        <MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
          <BaseURL>https://media.test/root/</BaseURL>
          <Period>
            <BaseURL>p1/</BaseURL>
            <AdaptationSet mimeType="video/mp4">
              <BaseURL>v/</BaseURL>
              <Representation bandwidth="1000" height="720" width="1280">
                <BaseURL>clip.mp4</BaseURL>
              </Representation>
            </AdaptationSet>
          </Period>
        </MPD>"""
        candidates = parse_dash_manifest(mpd, MPD_BASE)
        self.assertEqual(candidates[0].url, "https://media.test/root/p1/v/clip.mp4")
        self.assertEqual(candidates[0].audio_url, "")

    def test_drm_manifest_returns_no_candidates(self):
        self.assertTrue(dash_is_drm_protected(MPD_DRM))
        self.assertFalse(dash_is_drm_protected(MPD_PLAIN))
        self.assertEqual(parse_dash_manifest(MPD_DRM, MPD_BASE), [])
        self.assertFalse(dash_is_drm_protected("<xml"))

    def test_manifest_without_direct_base_url_is_skipped(self):
        self.assertEqual(parse_dash_manifest(MPD_SEGMENT_TEMPLATE, MPD_BASE), [])

    def test_malformed_or_unrelated_xml_returns_empty(self):
        self.assertEqual(parse_dash_manifest("", MPD_BASE), [])
        self.assertEqual(parse_dash_manifest("<MPD><Period>", MPD_BASE), [])
        self.assertEqual(parse_dash_manifest("<html><body>yok</body></html>", MPD_BASE), [])

    def test_dtd_and_entity_declarations_are_rejected(self):
        payloads = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE MPD [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
            '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period/></MPD>',
            '<!DOCTYPE MPD SYSTEM "http://evil.test/manifest.dtd">'
            '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period/></MPD>',
            '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011">'
            '<!ENTITY xxe SYSTEM "file:///etc/passwd"><Period/></MPD>',
        )
        for payload in payloads:
            with self.subTest(payload=payload[:40]):
                self.assertFalse(dash_is_drm_protected(payload))
                self.assertEqual(parse_dash_manifest(payload, MPD_BASE), [])

    def test_fetch_dash_candidates_uses_fetch_text(self):
        with mock.patch(
            "core.sniff.fetch_text",
            return_value=(MPD_PLAIN, MPD_BASE, "application/dash+xml"),
        ) as fetch:
            candidates = fetch_dash_candidates(
                MPD_BASE, config=SimpleNamespace(get=lambda *_a: None)
            )
        fetch.assert_called_once()
        self.assertEqual(candidates[0].url, "https://cdn.test/dash/video_1080.mp4")
        self.assertFalse(fetch_dash_candidates("ftp://x/y.mpd"))

    def test_fetch_dash_candidates_rejects_non_mpd_body(self):
        with mock.patch(
            "core.sniff.fetch_text",
            return_value=("<html>yok</html>", "https://cdn.test/x.mpd", "text/html"),
        ):
            self.assertEqual(fetch_dash_candidates(MPD_BASE), [])


class SniffJunkFilterTests(unittest.TestCase):
    def test_tracking_and_subtitle_urls_are_filtered(self):
        html = """
        <script>
          fetch("https://www.google-analytics.com/collect?v=1");
          fetch("https://cdn.test/cdn-cgi/rum?");
          var subs = "https://cdn.test/txt/sublist_aud1.txt?s=abc";
          var srt = "https://cdn.test/subtitles/tr.srt";
          var peek = "https://cdn.test/api/stats";
        </script>
        <video src="https://cdn.test/media/movie.mp4"></video>
        """
        streams = sniff_text(html, "https://site.test/watch")
        urls = [item.url for item in streams]
        self.assertIn("https://cdn.test/media/movie.mp4", urls)
        for junk in (
            "https://www.google-analytics.com/collect?v=1",
            "https://cdn.test/cdn-cgi/rum?",
            "https://cdn.test/txt/sublist_aud1.txt?s=abc",
            "https://cdn.test/subtitles/tr.srt",
            "https://cdn.test/api/stats",
        ):
            self.assertNotIn(junk, urls, junk)

    def test_media_extension_on_ad_host_is_kept_but_lower_scored(self):
        html = (
            '<video src="https://cdn.test/movie.mp4"></video>'
            '<script>var ad = "https://ads.doubleclick.net/ad/preview.mp4";</script>'
        )
        streams = sniff_text(html, "https://site.test/")
        urls = [item.url for item in streams]
        self.assertIn("https://ads.doubleclick.net/ad/preview.mp4", urls)
        self.assertLess(streams[-1].score, streams[0].score)


class FetchTextSecurityTests(unittest.TestCase):
    def test_private_url_is_rejected_without_network(self):
        result = fetch_text("http://127.0.0.1/admin", config=SimpleNamespace(get=lambda *_a: False))
        self.assertEqual(result, ("", "", ""))

    def test_private_url_allowed_with_explicit_setting(self):
        session = mock.Mock()
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.url = "http://192.168.1.5/index.m3u8"
        response.headers = {"Content-Type": "application/vnd.apple.mpegurl"}
        response.iter_content.return_value = [b"#EXTM3U\n"]
        response.encoding = "utf-8"
        session.get.return_value = response
        config = SimpleNamespace(get=lambda key, default=None: True if key == "allow_local_network" else default)
        text, final, content_type = fetch_text(
            "http://192.168.1.5/index.m3u8", config=config, session=session
        )
        self.assertIn("#EXTM3U", text)
        self.assertEqual(final, "http://192.168.1.5/index.m3u8")
        self.assertIn("mpegurl", content_type)

    def test_redirect_to_private_url_is_rejected(self):
        session = mock.Mock()
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.url = "http://127.0.0.1/secret"
        response.headers = {"Content-Type": "text/html"}
        response.iter_content.return_value = [b"secret"]
        response.encoding = "utf-8"
        session.get.return_value = response
        result = fetch_text(
            "https://public.test/start",
            config=SimpleNamespace(get=lambda *_a: False),
            session=session,
        )
        self.assertEqual(result, ("", "", ""))


if __name__ == "__main__":
    unittest.main()
