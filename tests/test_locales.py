"""Dil dosyalarının eksiksiz ve tutarlı olduğunu doğrular."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from installer_strings import STRINGS

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"


class LocaleParityTests(unittest.TestCase):
    def test_languages_have_same_keys(self):
        translations = {}
        for language in ("tr", "en"):
            path = LOCALES_DIR / f"{language}.json"
            translations[language] = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(
            set(translations["tr"]),
            set(translations["en"]),
            "Türkçe ve İngilizce dil dosyalarındaki anahtarlar eşleşmiyor.",
        )

    def test_new_ui_keys_exist(self):
        required = {
            "downloads.open_folder",
            "captures.pause",
            "captures.resume",
            "captures.copy",
            "captures.copied",
            "settings.restart_required",
            "stats.capture_paused",
            "cli.help",
            "cli.version",
            "downloads.batch",
            "downloads.batch_title",
            "downloads.toast.batch_summary",
            "settings.auto_retry",
            "settings.auto_retry_limit",
            "task.detail.auto_retry",
            "extension.firefox_ready",
            "extension.firefox_ready_starting",
            "extension.firefox_ready_opened",
            "extension.firefox_ready_failed_toast",
            "extension.firefox_ready_failed_title",
            "extension.firefox_ready_failed",
            "tray.pause_all",
            "tray.resume_all",
            "tray.background_running",
            "settings.close_to_tray",
            "settings.close_to_tray_hint",
            "settings.api_token_copy",
            "settings.api_token_generate",
            "settings.api_token_copied",
            "settings.api_token_generated",
            "settings.err.api_token_empty",
            "settings.err.api_token_copy",
            "settings.allow_silent_video",
            "settings.allow_silent_video_hint",
        }
        for language in ("tr", "en"):
            data = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))
            with self.subTest(language=language):
                self.assertTrue(required <= set(data))

    def test_installer_strings_have_same_keys(self):
        self.assertEqual(set(STRINGS["tr"]), set(STRINGS["en"]))
        for language, values in STRINGS.items():
            for key, value in values.items():
                with self.subTest(language=language, key=key):
                    self.assertTrue(value.strip())

    def test_firefox_and_server_security_keys_exist(self):
        required = {
            "server.error.rate_limit",
            "server.error.origin",
            "server.error.host",
            "server.error.body",
            "server.error.too_large",
            "server.error.json",
            "server.error.json_object",
            "server.error.task_not_found",
            "server.error.not_found",
            "server.error.token",
            "server.error.priority",
            "server.dashboard.running",
            "server.dashboard.desc",
            "server.dashboard.version",
            "server.dashboard.active",
            "server.dashboard.captures",
            "server.dashboard.download_dir",
            "server.dashboard.api",
            "firefox.geckodriver.version_mismatch",
            "firefox.geckodriver.checksum_mismatch",
            "firefox.geckodriver.too_many_members",
            "firefox.adblock.invalid",
            "firefox.launch.busy",
            "firefox.cli.error",
            "netguard.invalid_url",
            "netguard.blocked_private",
            "netguard.redirect_loop",
            "netguard.too_many_redirects",
        }
        for language in ("tr", "en"):
            data = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))
            with self.subTest(language=language):
                self.assertTrue(required <= set(data))


if __name__ == "__main__":
    unittest.main()
