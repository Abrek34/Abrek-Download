"""Uygulama yardımcıları: ikinci örnek URL kuyruğu ve köprü başlıkları."""

from __future__ import annotations

import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from contextlib import redirect_stderr
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

import app


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class QueueUrlViaApiTests(unittest.TestCase):
    def test_sends_configured_token_header(self):
        config = SimpleNamespace(
            get=lambda key, default=None: (
                "pano-token-123456" if key == "api_token" else default
            )
        )
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"ok": True}),
            ) as urlopen,
        ):
            self.assertTrue(app.queue_url_via_api("https://x.test/video.mp4"))

        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertEqual(headers.get("x-abrek-token"), "pano-token-123456")
        self.assertEqual(headers.get("content-type"), "application/json")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {"url": "https://x.test/video.mp4"},
        )
        self.assertEqual(urlopen.call_args.kwargs.get("timeout"), 2.0)

    def test_omits_token_header_for_legacy_empty_token(self):
        config = SimpleNamespace(
            get=lambda key, default=None: "" if key == "api_token" else default
        )
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"ok": True}),
            ) as urlopen,
        ):
            self.assertTrue(app.queue_url_via_api("https://x.test/video.mp4"))
        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertNotIn("x-abrek-token", headers)

    def test_config_failure_still_attempts_legacy_request(self):
        with (
            mock.patch.object(app, "Config", side_effect=OSError("okunamadı")),
            mock.patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"ok": True}),
            ) as urlopen,
        ):
            self.assertTrue(app.queue_url_via_api("https://x.test/video.mp4"))
        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertNotIn("x-abrek-token", headers)

    def test_non_ok_response_returns_false(self):
        config = SimpleNamespace(get=lambda _key, default=None: default)
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"ok": False}),
            ),
        ):
            self.assertFalse(app.queue_url_via_api("https://x.test/video.mp4"))


class LoggingSecurityTests(unittest.TestCase):
    def test_setup_logging_uses_private_file_and_redacts_sensitive_lines(self):
        root = logging.getLogger()
        old_level = root.level
        old_handlers = list(root.handlers)
        had_flag = hasattr(root, "_videoavci_configured")
        old_flag = getattr(root, "_videoavci_configured", None)
        try:
            with tempfile.TemporaryDirectory() as directory:
                log_dir = Path(directory) / "logs"
                with (
                    mock.patch.object(app, "LOG_DIR", log_dir),
                    mock.patch.object(
                        app,
                        "ensure_dirs",
                        lambda: log_dir.mkdir(parents=True, exist_ok=True),
                    ),
                ):
                    for handler in list(root.handlers):
                        root.removeHandler(handler)
                    if had_flag:
                        delattr(root, "_videoavci_configured")
                    app.setup_logging()
                    handlers_after_first = list(root.handlers)
                    app.setup_logging()
                    self.assertEqual(list(root.handlers), handlers_after_first)
                    log_dir_mode = log_dir.stat().st_mode & 0o777
                    file_handlers = [
                        handler
                        for handler in root.handlers
                        if isinstance(handler, app.SecureRotatingFileHandler)
                    ]
                    self.assertEqual(len(file_handlers), 1)
                    log = logging.getLogger("test.security")
                    log.info(
                        "Authorization: Bearer GIZLI1\n"
                        "Cookie: session=GIZLI2\n"
                        "Probe: https://cdn.test/video.mp4?token=GIZLI3"
                    )
                    file_handlers[0].flush()
                log_file = log_dir / "app.log"
                mode = log_file.stat().st_mode & 0o777
                text = log_file.read_text(encoding="utf-8")
        finally:
            for handler in list(root.handlers):
                root.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
            for handler in old_handlers:
                root.addHandler(handler)
            root.setLevel(old_level)
            if had_flag:
                root._videoavci_configured = old_flag
            elif hasattr(root, "_videoavci_configured"):
                delattr(root, "_videoavci_configured")
        self.assertEqual(mode, 0o600)
        self.assertEqual(log_dir_mode, 0o700)
        self.assertNotIn("GIZLI1", text)
        self.assertNotIn("GIZLI2", text)
        self.assertNotIn("GIZLI3", text)
        self.assertIn("Authorization: ***", text)
        self.assertIn("token=***", text)


class CliFlagTests(unittest.TestCase):
    def test_version_and_help_flags_exit_before_gui(self):
        with mock.patch("builtins.print") as printed:
            self.assertEqual(app.handle_cli_flags(["--version"]), 0)
        self.assertIn(app.VERSION, printed.call_args.args[0])
        with mock.patch("builtins.print") as printed:
            self.assertEqual(app.handle_cli_flags(["-h"]), 0)
        self.assertIn(app.VERSION, printed.call_args.args[0])
        with mock.patch("builtins.print") as printed:
            self.assertIsNone(app.handle_cli_flags(["--baska"]))
        printed.assert_not_called()

    def test_main_returns_early_for_version_flag(self):
        with (
            mock.patch.object(app, "handle_cli_flags", return_value=0),
            mock.patch.object(app, "setup_logging") as setup_logging,
            mock.patch.object(app, "acquire_instance_lock") as lock,
        ):
            self.assertEqual(app.main(), 0)
        setup_logging.assert_not_called()
        lock.assert_not_called()


class InstanceLockTests(unittest.TestCase):
    def test_acquire_instance_lock_excludes_second_instance_until_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(app, "STATE_DIR", Path(directory)):
                handle = app.acquire_instance_lock()
                try:
                    self.assertIsNotNone(handle)
                    self.assertNotEqual(handle, False)
                    self.assertEqual(
                        (Path(directory) / "app.lock").read_text(encoding="utf-8"),
                        str(os.getpid()),
                    )
                    self.assertFalse(app.acquire_instance_lock())
                finally:
                    handle.close()
                again = app.acquire_instance_lock()
                self.assertIsNotNone(again)
                self.assertNotEqual(again, False)
                again.close()

    def test_acquire_instance_lock_returns_none_when_file_cannot_open(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(
                app, "STATE_DIR", Path(directory) / "missing-dir"
            ), mock.patch.object(app.log, "exception"):
                self.assertIsNone(app.acquire_instance_lock())


class QueueUrlViaApiFailureTests(unittest.TestCase):
    def test_non_2xx_or_transport_failure_returns_false(self):
        config = SimpleNamespace(get=lambda _key, default=None: "")
        for response in (
            FakeResponse({"ok": True}, status=500),
            FakeResponse({}),
        ):
            with (
                mock.patch.object(app, "Config", return_value=config),
                mock.patch("urllib.request.urlopen", return_value=response),
            ):
                self.assertFalse(app.queue_url_via_api("https://x.test/v.mp4"))
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen", side_effect=OSError("bağlantı yok")
            ),
        ):
            self.assertFalse(app.queue_url_via_api("https://x.test/v.mp4"))

    def test_malformed_json_response_returns_false(self):
        class BrokenJsonResponse(FakeResponse):
            def read(self):
                return b"json-degil"

        config = SimpleNamespace(get=lambda _key, default=None: "")
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen",
                return_value=BrokenJsonResponse({}),
            ),
        ):
            self.assertFalse(app.queue_url_via_api("https://x.test/v.mp4"))

    def test_config_get_failure_still_posts_without_token(self):
        config = SimpleNamespace(
            get=mock.Mock(side_effect=RuntimeError("bozuk ayar"))
        )
        with (
            mock.patch.object(app, "Config", return_value=config),
            mock.patch(
                "urllib.request.urlopen",
                return_value=FakeResponse({"ok": True}),
            ) as urlopen,
        ):
            self.assertTrue(app.queue_url_via_api("https://x.test/v.mp4"))
        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertNotIn("x-abrek-token", headers)


class MainDispatchTests(unittest.TestCase):
    def test_second_instance_queues_url_or_shows_already_running(self):
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value="https://x.test/v"),
            mock.patch.object(app, "acquire_instance_lock", return_value=False),
            mock.patch.object(app, "queue_url_via_api", return_value=True),
            mock.patch.object(app, "show_already_running") as already,
            mock.patch("builtins.print") as printed,
        ):
            self.assertEqual(app.main(), 0)
        printed.assert_called_once_with(app.t("cli.url_queued"))
        already.assert_not_called()
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value="https://x.test/v"),
            mock.patch.object(app, "acquire_instance_lock", return_value=False),
            mock.patch.object(app, "queue_url_via_api", return_value=False),
            mock.patch.object(app, "show_already_running") as already,
        ):
            self.assertEqual(app.main(), 0)
        already.assert_called_once_with()

    def test_lock_open_failure_returns_error_code(self):
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value=None),
            mock.patch.object(app, "acquire_instance_lock", return_value=None),
            mock.patch.object(app, "DownloadManager") as manager_cls,
        ):
            self.assertEqual(app.main(), 1)
        manager_cls.assert_not_called()

    def test_successful_run_shuts_down_manager_server_and_lock(self):
        fake_lock = mock.Mock()
        fake_lock.fileno.return_value = 5
        fake_config = mock.Mock()
        fake_manager = mock.Mock()
        fake_server = mock.Mock()
        fake_app = mock.Mock()
        fake_app._closed_cleanly = False
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value=None),
            mock.patch.object(app, "acquire_instance_lock", return_value=fake_lock),
            mock.patch.object(app, "Config", return_value=fake_config),
            mock.patch.object(app, "DownloadManager", return_value=fake_manager),
            mock.patch.object(app, "ApiServer", return_value=fake_server),
            mock.patch.object(app, "VideoAvciApp", return_value=fake_app),
            mock.patch.object(app, "fcntl") as fcntl_module,
            mock.patch.object(app.log, "info"),
        ):
            self.assertEqual(app.main(), 0)
        fake_config.ensure_api_token.assert_called_once_with()
        fake_server.start.assert_called_once_with()
        fake_app.mainloop.assert_called_once_with()
        fake_manager.shutdown.assert_called_once_with(timeout=4.0)
        fake_server.stop.assert_called_once_with()
        fcntl_module.flock.assert_called_with(5, fcntl_module.LOCK_UN)
        fake_lock.close.assert_called_once_with()

    def test_server_start_failure_is_reported_to_gui(self):
        fake_lock = mock.Mock()
        fake_lock.fileno.return_value = 5
        fake_manager = mock.Mock()
        fake_server = mock.Mock()
        fake_server.start.side_effect = OSError("port meşgul")
        fake_app = mock.Mock()
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value=None),
            mock.patch.object(app, "acquire_instance_lock", return_value=fake_lock),
            mock.patch.object(app, "Config", return_value=mock.Mock()),
            mock.patch.object(app, "DownloadManager", return_value=fake_manager),
            mock.patch.object(app, "ApiServer", return_value=fake_server),
            mock.patch.object(app, "VideoAvciApp", return_value=fake_app) as app_cls,
            mock.patch.object(app, "fcntl"),
            mock.patch.object(app.log, "info"),
        ):
            self.assertEqual(app.main(), 0)
        self.assertEqual(app_cls.call_args.args[3], "port meşgul")

    def test_gui_crash_returns_nonzero_and_cleans_up(self):
        fake_lock = mock.Mock()
        fake_lock.fileno.return_value = 5
        fake_manager = mock.Mock()
        fake_server = mock.Mock()
        with (
            mock.patch.object(app, "setup_logging"),
            mock.patch.object(app, "first_url_argument", return_value=None),
            mock.patch.object(app, "acquire_instance_lock", return_value=fake_lock),
            mock.patch.object(app, "Config", return_value=mock.Mock()),
            mock.patch.object(app, "DownloadManager", return_value=fake_manager),
            mock.patch.object(app, "ApiServer", return_value=fake_server),
            mock.patch.object(app, "VideoAvciApp", side_effect=RuntimeError("tk yok")),
            mock.patch.object(app, "fcntl"),
            mock.patch.object(app.log, "exception"),
            mock.patch.object(app.log, "info"),
        ):
            self.assertEqual(app.main(), 1)
        fake_manager.shutdown.assert_called_once_with(timeout=4.0)
        fake_server.stop.assert_called_once_with()
        fake_lock.close.assert_called_once_with()

    def test_show_already_running_falls_back_to_stderr_without_tk(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(app.tk, "Tk", side_effect=RuntimeError("display yok")),
            redirect_stderr(stderr),
        ):
            app.show_already_running()
        self.assertIn(app.t("app.already_running_stderr"), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
