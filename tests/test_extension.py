"""Tarayıcı eklentisi sözleşme testleri."""

from __future__ import annotations

import json
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"


class ExtensionContractTests(unittest.TestCase):
    def _manifest(self, browser: str) -> dict:
        return json.loads((EXT / browser / "manifest.json").read_text(encoding="utf-8"))

    def test_manifests_share_core_contract(self):
        chrome = self._manifest("chrome")
        firefox = self._manifest("firefox")
        self.assertEqual(chrome["manifest_version"], 3)
        self.assertEqual(firefox["manifest_version"], 3)
        self.assertEqual(chrome["name"], firefox["name"])
        self.assertEqual(chrome["version"], firefox["version"])
        self.assertEqual(chrome["permissions"], firefox["permissions"])
        self.assertEqual(chrome["host_permissions"], firefox["host_permissions"])
        self.assertEqual(chrome["icons"], firefox["icons"])
        self.assertEqual(chrome["content_scripts"], firefox["content_scripts"])
        self.assertEqual(chrome["action"], firefox["action"])
        self.assertEqual(chrome["background"]["service_worker"], "background.js")
        self.assertEqual(firefox["background"]["scripts"], ["background.js"])

    def test_manifest_differences_are_explicitly_limited(self):
        chrome = self._manifest("chrome")
        firefox = self._manifest("firefox")
        chrome_only = set(chrome) - set(firefox)
        firefox_only = set(firefox) - set(chrome)
        self.assertEqual(chrome_only, {"minimum_chrome_version"})
        self.assertEqual(firefox_only, {"browser_specific_settings"})
        chrome_common = {
            key: value
            for key, value in chrome.items()
            if key not in {"background", "minimum_chrome_version"}
        }
        firefox_common = {
            key: value
            for key, value in firefox.items()
            if key not in {"background", "browser_specific_settings"}
        }
        self.assertEqual(chrome_common, firefox_common)
        self.assertEqual(chrome["background"], {"service_worker": "background.js"})
        self.assertEqual(firefox["background"], {"scripts": ["background.js"]})
        self.assertEqual(chrome["minimum_chrome_version"], "102")
        self.assertEqual(
            firefox["browser_specific_settings"],
            {
                "gecko": {
                    "id": "videoavci@local",
                    "strict_min_version": "115.0",
                }
            },
        )

    def test_only_manifest_differs_between_browser_packages(self):
        chrome_dir = EXT / "chrome"
        firefox_dir = EXT / "firefox"
        chrome_files = {path.name for path in chrome_dir.iterdir() if path.is_file()}
        firefox_files = {path.name for path in firefox_dir.iterdir() if path.is_file()}
        self.assertEqual(chrome_files, firefox_files)
        for name in sorted(chrome_files - {"manifest.json"}):
            with self.subTest(file=name):
                self.assertEqual(
                    (chrome_dir / name).read_bytes(),
                    (firefox_dir / name).read_bytes(),
                )

    def test_security_pairing_contract(self):
        for browser in ("chrome", "firefox"):
            base = EXT / browser
            html = (base / "popup.html").read_text(encoding="utf-8")
            popup = (base / "popup.js").read_text(encoding="utf-8")
            background = (base / "background.js").read_text(encoding="utf-8")
            self.assertIn('id="securityCard"', html)
            self.assertIn('id="apiToken"', html)
            self.assertNotIn("requireToken", html)
            self.assertNotIn("requireToken", popup)
            self.assertIn("X-Abrek-Token", popup)
            self.assertIn("X-Abrek-Token", background)
            self.assertIn("settings.apiToken", background)
            self.assertIn("health.token_required && health.token_ok === false", popup)
            self.assertIn("reportApiError", popup)
            self.assertIn("needs-pairing", popup)

    def test_assets_exist_and_icons_are_sized(self):
        expected_assets = {
            "background.js",
            "content.js",
            "popup.js",
            "popup.html",
            "popup.css",
            "manifest.json",
            "icon16.png",
            "icon32.png",
            "icon48.png",
            "icon128.png",
        }
        for browser in ("chrome", "firefox"):
            base = EXT / browser
            self.assertTrue(expected_assets.issubset({path.name for path in base.iterdir()}))
            for size, filename in (
                (16, "icon16.png"),
                (32, "icon32.png"),
                (48, "icon48.png"),
                (128, "icon128.png"),
            ):
                with (base / filename).open("rb") as handle:
                    header = handle.read(24)
                self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                width, height = struct.unpack(">II", header[16:24])
                self.assertEqual((width, height), (size, size))

    def test_quality_options_are_consistent(self):
        content = (EXT / "chrome" / "content.js").read_text(encoding="utf-8")
        popup_html = (EXT / "chrome" / "popup.html").read_text(encoding="utf-8")
        popup_js = (EXT / "chrome" / "popup.js").read_text(encoding="utf-8")
        for browser in ("chrome", "firefox"):
            self.assertEqual(
                (EXT / browser / "content.js").read_text(encoding="utf-8"),
                content,
            )
            self.assertEqual(
                (EXT / browser / "popup.html").read_text(encoding="utf-8"),
                popup_html,
            )
            self.assertEqual(
                (EXT / browser / "popup.js").read_text(encoding="utf-8"),
                popup_js,
            )
        for quality in ("best", "2160", "1440", "1080", "720", "480", "audio"):
            self.assertIn(f"['{quality}',", content)
            self.assertIn(f'value="{quality}"', popup_html)
        for quality in ("2160", "1440", "1080", "720", "480"):
            self.assertIn(f"'{quality}': '{quality}p'", popup_js)
        self.assertIn("Videoyu indir", popup_html)
        self.assertIn("En iyi kalite (video + ses)", popup_html)
        self.assertIn("Videoyu indir", popup_js)
        self.assertIn("Videoyu indir", content)
        self.assertNotIn("⚡ En İyi", content)
        for browser in ("chrome", "firefox"):
            self.assertIn(
                "isJunkCapturedUrl",
                (EXT / browser / "popup.js").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "isJunkCapturedUrl",
                (EXT / browser / "content.js").read_text(encoding="utf-8"),
            )
        # Eklenti penceresinde kafa karıştıran manuel gönderim düğmeleri yok.
        for browser in ("chrome", "firefox"):
            popup = (EXT / browser / "popup.js").read_text(encoding="utf-8")
            html = (EXT / browser / "popup.html").read_text(encoding="utf-8")
            self.assertNotIn("sendItem", popup)
            self.assertNotIn("el('sendAll')", popup)
            self.assertNotIn("Tümünü gönder", html)
            self.assertNotIn(">Gönder<", popup)

    def test_extension_filters_subtitles_and_embed_pages(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("SUBTITLE_PATH", background)
            self.assertIn("isMasterPlaylist", background)
            self.assertIn("ANA VİDEO", background)
            self.assertIn("/\\/embed(?:\\/|$)/i.test(pathname)", background)
            self.assertIn("message.kind || item.kind", background)

    def test_api_contract(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("http://127.0.0.1:8765", background)
            for endpoint in ("/api/health", "/api/captures", "/api/download"):
                self.assertIn(endpoint, background)
        server = (ROOT / "core" / "server.py").read_text(encoding="utf-8")
        for endpoint in (
            "/api/health",
            "/api/captures",
            "/api/tasks",
            "/api/stats",
            "/api/download",
        ):
            self.assertIn(endpoint, server)

    def test_pending_retry_respects_capture_pause(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            retry_body = background.split("async function retryPending()", 1)[1]
            retry_body = retry_body.split("async function handleDetection", 1)[0]
            self.assertIn("isCapturePaused()", retry_body)

    def test_background_ignores_analytics_and_beacons(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("JUNK_URL", background)
            self.assertIn("JUNK_HOSTS", background)
            self.assertIn("cdn-cgi", background)
            self.assertIn("google-analytics", background)
            should_ignore = background.split("function shouldIgnore(url)", 1)[1]
            should_ignore = should_ignore.split("function isVideoPageUrl", 1)[0]
            self.assertIn("JUNK_URL.test(url)", should_ignore)
            self.assertIn("JUNK_HOSTS.test(host)", should_ignore)
            # Eski geniş "cdn"/"play" eşleşmesi rum/log isteklerini yakalıyordu.
            self.assertNotIn("|media|cdn|m3u8|", background)
            self.assertNotIn("|play|master|", background)

    def test_firefox_ready_button_contract(self):
        source = (ROOT / "ui" / "extension.py").read_text(encoding="utf-8")
        self.assertIn("launch_firefox_ready", source)
        self.assertIn("extension.firefox_ready", source)
        self.assertIn("firefox_ready_button", source)
        self.assertIn("open_firefox_ready", source)
        launcher = (ROOT / "core" / "firefox_ready.py").read_text(encoding="utf-8")
        self.assertIn("/moz/addon/install", launcher)
        self.assertIn("temporary", launcher)
        self.assertIn("--install-geckodriver", launcher)

    def test_network_hooks_cover_object_and_iframe_requests(self):
        expected = "types: ['media', 'xmlhttprequest', 'other', 'object', 'sub_frame']"
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertEqual(background.count(expected), 2)


if __name__ == "__main__":
    unittest.main()