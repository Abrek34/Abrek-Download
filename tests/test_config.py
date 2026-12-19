"""Yapılandırma yolları ve değer doğrulama testleri."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.config import (
    API_TOKEN_MIN_LENGTH,
    DEFAULT_DOWNLOAD_DIR,
    Config,
    _xdg_dir,
    _xdg_download_dir,
    generate_api_token,
    is_valid_api_token,
    normalize_api_token,
)


class XdgPathTests(unittest.TestCase):
    def test_absolute_environment_path_wins(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(os.environ, {"XDG_DATA_HOME": directory}),
        ):
            self.assertEqual(_xdg_dir("XDG_DATA_HOME", ".local/share"), Path(directory))

    def test_relative_environment_path_is_ignored(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(os.environ, {"XDG_DATA_HOME": "relative/path"}),
        ):
            home = Path(directory)
            self.assertEqual(
                _xdg_dir("XDG_DATA_HOME", ".local/share", home),
                home / ".local/share",
            )

    def test_download_dir_is_read_from_user_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            config_home = root / "config"
            config_home.mkdir()
            (config_home / "user-dirs.dirs").write_text(
                'XDG_DOWNLOAD_DIR="$HOME/İndirilenler"\n',
                encoding="utf-8",
            )
            self.assertEqual(
                _xdg_download_dir(home=home, config_home=config_home),
                home / "İndirilenler",
            )

    def test_download_dir_falls_back_to_existing_localized_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "İndirilenler").mkdir()
            self.assertEqual(
                _xdg_download_dir(home=home, config_home=home / ".config"),
                home / "İndirilenler",
            )

    def test_download_dir_falls_back_to_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(
                _xdg_download_dir(home=home, config_home=home / ".config"),
                home / "Downloads",
            )


class ConfigValidationTests(unittest.TestCase):
    def test_load_coerces_types_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "auto_retry": "false",
                        "auto_resume": "0",
                        "notify_captures": "no",
                        "notify_downloads": 0,
                        "capture_paused": "true",
                        "watch_clipboard": "yes",
                        "download_subtitles": "off",
                        "allow_local_network": "false",
                        "organize_by_type": "yes",
                        "allow_silent_video": "evet",
                        "close_to_tray": "yes",
                        "theme": "neon",
                        "shutdown_on_finish": "reboot",
                        "language": "de",
                        "cookies_browser": "edge",
                        "default_quality": "8k",
                        "max_concurrent": "99",
                        "connections": 0,
                        "speed_limit_kbps": -4,
                        "auto_retry_limit": 42,
                        "download_dir": None,
                        "subtitle_langs": 123,
                        "window_geometry": ["x"],
                    }
                ),
                encoding="utf-8",
            )

            config = Config(path)

        self.assertFalse(config.get("auto_retry"))
        self.assertFalse(config.get("auto_resume"))
        self.assertFalse(config.get("notify_captures"))
        self.assertFalse(config.get("notify_downloads"))
        self.assertTrue(config.get("capture_paused"))
        self.assertTrue(config.get("watch_clipboard"))
        self.assertFalse(config.get("download_subtitles"))
        self.assertFalse(config.get("allow_local_network"))
        self.assertTrue(config.get("organize_by_type"))
        self.assertTrue(config.get("allow_silent_video"))
        self.assertTrue(config.get("close_to_tray"))
        self.assertEqual(config.get("theme"), "dark")
        self.assertEqual(config.get("shutdown_on_finish"), "none")
        self.assertEqual(config.get("language"), "tr")
        self.assertEqual(config.get("cookies_browser"), "none")
        self.assertEqual(config.get("default_quality"), "best")
        self.assertEqual(config.get("max_concurrent"), 5)
        self.assertEqual(config.get("connections"), 1)
        self.assertEqual(config.get("speed_limit_kbps"), 0)
        self.assertEqual(config.get("auto_retry_limit"), 5)
        self.assertEqual(config.get("download_dir"), str(DEFAULT_DOWNLOAD_DIR))
        self.assertEqual(config.get("subtitle_langs"), "tr,en")
        self.assertEqual(config.get("window_geometry"), "")

    def test_security_and_organization_defaults_are_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(Path(directory) / "config.json")
        self.assertFalse(config.get("allow_local_network"))
        self.assertFalse(config.get("allow_remote_components"))
        self.assertFalse(config.get("organize_by_type"))
        self.assertFalse(config.get("allow_silent_video"))
        self.assertFalse(config.get("close_to_tray"))

    def test_silent_video_setting_defaults_false_and_normalizes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"allow_silent_video": "kapalı"}), encoding="utf-8")
            self.assertFalse(Config(path).get("allow_silent_video"))
            path.write_text(json.dumps({"allow_silent_video": 1}), encoding="utf-8")
            self.assertTrue(Config(path).get("allow_silent_video"))
            path.write_text(json.dumps({"allow_silent_video": "on"}), encoding="utf-8")
            self.assertTrue(Config(path).get("allow_silent_video"))

    def test_load_handles_infinite_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                '{"max_concurrent": 1e999, "connections": -1e999}',
                encoding="utf-8",
            )

            config = Config(path)

        self.assertEqual(config.get("max_concurrent"), 2)
        self.assertEqual(config.get("connections"), 4)

    def test_update_normalizes_before_saving(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            config = Config(path)
            config.update(
                {
                    "theme": "light",
                    "auto_retry": "false",
                    "max_concurrent": 9,
                    "download_dir": str(Path(directory) / "indirmeler"),
                }
            )

            stored = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(config.get("theme"), "light")
        self.assertFalse(config.get("auto_retry"))
        self.assertEqual(config.get("max_concurrent"), 5)
        self.assertEqual(stored["theme"], "light")
        self.assertFalse(stored["auto_retry"])

    def test_download_dir_property_creates_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "yeni" / "klasör"
            config = Config(Path(directory) / "config.json")
            config.update({"download_dir": str(target)})
            self.assertEqual(config.download_dir, target)
            self.assertTrue(target.is_dir())


class ApiTokenConfigTests(unittest.TestCase):
    def test_generated_tokens_are_unique_and_long_enough(self):
        first = generate_api_token()
        second = generate_api_token()
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(first), API_TOKEN_MIN_LENGTH)
        self.assertGreaterEqual(len(first), 24)

    def test_new_install_generates_and_persists_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            self.assertFalse(path.exists())
            config = Config(path)
            token = str(config.get("api_token") or "")
            self.assertGreaterEqual(len(token), API_TOKEN_MIN_LENGTH)
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored["api_token"], token)

            reloaded = Config(path)
            self.assertEqual(reloaded.get("api_token"), token)

    def test_existing_config_without_token_migrates_and_rewrites(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
            config = Config(path)
            token = config.get("api_token")
            self.assertTrue(is_valid_api_token(token))
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored["api_token"], token)
            self.assertEqual(stored["theme"], "light")

    def test_existing_config_with_empty_token_is_migrated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"api_token": ""}), encoding="utf-8")
            config = Config(path)
            token = config.get("api_token")
            self.assertTrue(is_valid_api_token(token))
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8"))["api_token"],
                token,
            )

    def test_invalid_tokens_are_rejected_and_replaced(self):
        for bad in (
            "short",
            "has space inside",
            "line\nbreak-token",
            "tab\tcharacter",
            "x" * 5000,
            "       ",
        ):
            with self.subTest(token=bad):
                self.assertFalse(is_valid_api_token(bad))
                self.assertEqual(normalize_api_token(bad), "")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"api_token": "secret"}), encoding="utf-8")
            config = Config(path)
            self.assertNotEqual(config.get("api_token"), "secret")
            self.assertTrue(is_valid_api_token(config.get("api_token")))
            config.update({"api_token": "bad token with spaces"})
            self.assertTrue(is_valid_api_token(config.get("api_token")))
            self.assertNotEqual(config.get("api_token"), "bad token with spaces")

    def test_ensure_api_token_generates_once_and_persists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"api_token": ""}), encoding="utf-8")
            config = Config(path)
            generated = config.ensure_api_token()
            self.assertGreaterEqual(len(generated), API_TOKEN_MIN_LENGTH)
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored["api_token"], generated)
            self.assertEqual(config.ensure_api_token(), generated)

    def test_ensure_api_token_keeps_existing_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"api_token": "mevcut-token-123"}), encoding="utf-8")
            config = Config(path)
            self.assertEqual(config.ensure_api_token(), "mevcut-token-123")


if __name__ == "__main__":
    unittest.main()
