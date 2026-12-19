"""Yerel API güvenlik kontrolleri testleri."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.config import API_TOKEN_MIN_LENGTH
from core.models import DownloadTask
from core.server import ApiHandler, ApiRateLimiter, host_allowed, origin_allowed

VALID_TOKEN = "super-secret-token"
CHROME_ORIGIN = "chrome-extension://" + "a" * 32
MOZ_ORIGIN = "moz-extension://12345678-1234-1234-1234-123456789abc"
SAFARI_ORIGIN = "safari-web-extension://com.abrek.download"


class HostAllowedTests(unittest.TestCase):
    def test_allows_local_addresses(self):
        for value in (
            "127.0.0.1",
            "127.0.0.1:8765",
            "localhost",
            "localhost:8765",
            "LOCALHOST:8765",
        ):
            with self.subTest(value=value):
                self.assertTrue(host_allowed(value))

    def test_rejects_missing_and_foreign_hosts(self):
        for value in (
            None,
            "",
            "   ",
            "evil.example",
            "127.0.0.1.evil.example",
            "192.168.1.10:8765",
            "localhost.evil.example",
            "0.0.0.0:8765",
        ):
            with self.subTest(value=value):
                self.assertFalse(host_allowed(value))


class OriginAllowedTests(unittest.TestCase):
    def test_allows_extensions_and_local_dashboard(self):
        for value in (
            CHROME_ORIGIN,
            MOZ_ORIGIN,
            MOZ_ORIGIN.upper().replace("MOZ-EXTENSION://", "moz-extension://"),
            SAFARI_ORIGIN,
            "safari-extension://com.example.ext",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ):
            with self.subTest(value=value):
                self.assertTrue(origin_allowed(value))

    def test_rejects_empty_and_null_and_foreign_origins(self):
        for value in (
            None,
            "",
            "null",
            "https://evil.example",
            "http://127.0.0.1:9999",
            "chrome-extension://",
            "chrome-extension://abcdefghijklmnop",
            "chrome-extension://" + "z" * 32,
            "chrome-extension://" + "a" * 32 + "/path",
            "moz-extension://abcdefghijklmnop",
            "moz-extension://12345678-1234-1234-1234-123456789abz",
            "safari-web-extension://",
            "safari-web-extension://evil/path",
            "safari-web-extension://evil?x=1",
        ):
            with self.subTest(value=value):
                self.assertFalse(origin_allowed(value))


class ApiRouteTests(unittest.TestCase):
    def make_handler(self, path: str, manager) -> ApiHandler:
        handler = ApiHandler.__new__(ApiHandler)
        handler.path = path
        handler.headers = {}
        handler.manager = manager
        handler._check_host = lambda: True
        handler._check_origin = lambda: True
        handler._send_json = mock.Mock()
        handler._send_html = mock.Mock()
        return handler

    def test_get_stats(self):
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            stats=mock.Mock(return_value={"active": 1, "queued": 2, "retrying": 1}),
        )
        handler = self.make_handler("/api/stats", manager)
        handler.headers["X-Abrek-Token"] = VALID_TOKEN
        handler.do_GET()
        handler._send_json.assert_called_once_with(
            200, {"ok": True, "active": 1, "queued": 2, "retrying": 1}
        )

    def test_private_get_requires_configured_token(self):
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            stats=mock.Mock(),
        )
        handler = self.make_handler("/api/stats", manager)
        handler.do_GET()
        handler._send_json.assert_called_once()
        self.assertEqual(handler._send_json.call_args.args[0], 403)
        manager.stats.assert_not_called()

    def test_private_get_accepts_configured_token(self):
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            stats=mock.Mock(return_value={"active": 0, "queued": 0, "retrying": 0}),
        )
        handler = self.make_handler("/api/stats", manager)
        handler.headers["X-Abrek-Token"] = VALID_TOKEN
        handler.do_GET()
        self.assertEqual(handler._send_json.call_args.args[0], 200)
        manager.stats.assert_called_once()

    def test_get_task_detail(self):
        task = DownloadTask(url="https://x.test/a.mp4", retry_count=1)
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            get_task=mock.Mock(return_value=task),
        )
        handler = self.make_handler(f"/api/tasks/{task.id}", manager)
        handler.headers["X-Abrek-Token"] = VALID_TOKEN
        handler.do_GET()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["task"]["retry_count"], 1)

    def test_get_missing_task_returns_404(self):
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            get_task=mock.Mock(return_value=None),
        )
        handler = self.make_handler("/api/tasks/yok", manager)
        handler.headers["X-Abrek-Token"] = VALID_TOKEN
        handler.do_GET()
        self.assertEqual(handler._send_json.call_args.args[0], 404)

    def test_capture_download_endpoint(self):
        task = DownloadTask(url="https://x.test/a.mp4")
        manager = SimpleNamespace(
            config={"api_token": VALID_TOKEN},
            download_capture=mock.Mock(return_value=(task, False)),
        )
        handler = self.make_handler("/api/captures/c1/download", manager)
        handler.headers["X-Abrek-Token"] = VALID_TOKEN
        handler._read_json = lambda: {}
        handler.do_POST()
        manager.download_capture.assert_called_once_with("c1")
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertFalse(payload["duplicate"])

    def test_post_junk_capture_is_ignored(self):
        manager = SimpleNamespace(
            config={},
            add_capture=mock.Mock(),
        )
        handler = self.make_handler("/api/captures", manager)
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {
            "url": "https://hdcehennemi.com/cdn-cgi/rum?",
            "kind": "direct",
            "page_url": "https://hdcehennemi.com/",
            "title": "Hdfilmcehennemi",
        }
        handler.do_POST()
        manager.add_capture.assert_not_called()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["ignored"])

    def test_post_junk_download_is_ignored(self):
        manager = SimpleNamespace(
            add_url=mock.Mock(),
        )
        handler = self.make_handler("/api/download", manager)
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {
            "url": "https://srv12.cdnimages2535.shop/hls/film.mp4/txt/sublist_aud1.txt?s=abc",
            "kind": "hls",
        }
        handler.do_POST()
        manager.add_url.assert_not_called()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["ignored"])

    def test_post_page_download_is_not_filtered_as_junk(self):
        task = DownloadTask(url="https://hdfilmcehennemi.mobi/video/embed/TIJIhICXkXL/kn/")
        manager = SimpleNamespace(
            add_url=mock.Mock(return_value=(task, False)),
        )
        handler = self.make_handler("/api/download", manager)
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {
            "url": "https://hdfilmcehennemi.mobi/video/embed/TIJIhICXkXL/kn/",
            "kind": "page",
        }
        handler.do_POST()
        manager.add_url.assert_called_once()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertFalse(payload["duplicate"])

    def test_post_real_capture_reaches_manager(self):
        capture = SimpleNamespace(to_dict=lambda: {"id": "c1"})
        manager = SimpleNamespace(
            config={},
            add_capture=mock.Mock(return_value=(capture, False)),
        )
        handler = self.make_handler("/api/captures", manager)
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {
            "url": "https://hotstream.club/m3u/c1IwS1Zqc2Fpa08",
            "kind": "hls",
            "page_url": "https://hdcehennemi.com/film",
            "title": "Film",
        }
        handler.do_POST()
        manager.add_capture.assert_called_once()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["duplicate"])

    def test_private_network_preflight_header(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler.headers = {
            "Origin": CHROME_ORIGIN,
            "Access-Control-Request-Private-Network": "true",
        }
        headers = handler._cors_headers()
        self.assertEqual(headers["Access-Control-Allow-Private-Network"], "true")
        self.assertEqual(headers["Access-Control-Allow-Origin"], CHROME_ORIGIN)

    def test_private_network_header_not_sent_to_untrusted_origin(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler.headers = {
            "Origin": "https://evil.example",
            "Access-Control-Request-Private-Network": "true",
        }
        headers = handler._cors_headers()
        self.assertNotIn("Access-Control-Allow-Private-Network", headers)
        self.assertNotIn("Access-Control-Allow-Origin", headers)


class ApiRateLimiterTests(unittest.TestCase):
    def test_token_bucket_refills_and_tracks_clients_separately(self):
        limiter = ApiRateLimiter(capacity=2.0, refill_per_second=1.0)
        self.assertTrue(limiter.allow("a", now_value=0.0))
        self.assertTrue(limiter.allow("a", now_value=0.0))
        self.assertFalse(limiter.allow("a", now_value=0.0))
        self.assertTrue(limiter.allow("b", now_value=0.0))
        self.assertTrue(limiter.allow("a", now_value=1.0))
        self.assertFalse(limiter.allow("a", now_value=1.0))
        self.assertTrue(limiter.allow("a", now_value=10.0))

    def test_handler_returns_429_when_limited(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler.rate_limiter = ApiRateLimiter(capacity=1.0, refill_per_second=0.1)
        handler.client_address = ("127.0.0.1", 50000)
        handler._send_json = mock.Mock()
        self.assertTrue(handler._check_rate_limit())
        self.assertFalse(handler._check_rate_limit())
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 429)
        self.assertFalse(payload["ok"])

    def test_handler_without_rate_limiter_is_allowed(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler._send_json = mock.Mock()
        self.assertTrue(handler._check_rate_limit())
        handler._send_json.assert_not_called()


class ApiTokenAndBodyTests(unittest.TestCase):
    def make_handler(self, token: str = VALID_TOKEN, provided: str = ""):
        handler = ApiHandler.__new__(ApiHandler)
        handler.manager = SimpleNamespace(
            config=SimpleNamespace(get=lambda key, default=None: token if key == "api_token" else default)
        )
        handler.headers = {}
        if provided:
            handler.headers["X-Abrek-Token"] = provided
        handler._send_json = mock.Mock()
        return handler

    def test_token_check_uses_constant_time_compare(self):
        handler = self.make_handler(provided=VALID_TOKEN)
        with mock.patch("core.server.hmac.compare_digest", return_value=True) as compare:
            self.assertTrue(handler._token_allowed())
        compare.assert_called_once_with(
            VALID_TOKEN.encode("utf-8"), VALID_TOKEN.encode("utf-8")
        )

    def test_token_rejects_missing_wrong_and_accepts_correct(self):
        self.assertFalse(self.make_handler()._token_allowed())
        self.assertFalse(self.make_handler(provided="yanlis-token")._token_allowed())
        self.assertTrue(
            self.make_handler(provided=VALID_TOKEN)._token_allowed()
        )
        # Boş veya kısa/geçersiz token fail-closed davranır.
        self.assertFalse(self.make_handler(token="")._token_allowed())
        self.assertFalse(
            self.make_handler(token="", provided="")._token_allowed()
        )
        self.assertFalse(self.make_handler(token="secret")._token_allowed())
        self.assertFalse(
            self.make_handler(token="secret", provided="secret")._token_allowed()
        )
        self.assertFalse(
            self.make_handler(token="geçerli-token-123", provided="geçerli-token-123")
            ._token_allowed() is False
        )
        self.assertFalse(
            self.make_handler(token="bad token", provided="bad token")._token_allowed()
        )
        unicode_handler = self.make_handler(token="şifre-çğü", provided="şifre-çğü")
        self.assertTrue(unicode_handler._token_allowed())

    def test_read_json_rejects_negative_length(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler.headers = {"Content-Length": "-5"}
        handler.rfile = mock.Mock()
        handler._send_json = mock.Mock()
        self.assertIsNone(handler._read_json())
        handler.rfile.read.assert_not_called()
        self.assertEqual(handler._send_json.call_args.args[0], 400)

    def test_read_json_handles_empty_and_invalid_bodies(self):
        import io

        handler = ApiHandler.__new__(ApiHandler)
        handler._send_json = mock.Mock()
        handler.headers = {"Content-Length": "0"}
        handler.rfile = io.BytesIO(b"")
        self.assertEqual(handler._read_json(), {})

        handler.headers = {"Content-Length": "5"}
        handler.rfile = io.BytesIO(b"[1,2]")
        self.assertIsNone(handler._read_json())
        self.assertEqual(handler._send_json.call_args.args[0], 400)

        handler.headers = {"Content-Length": "3"}
        handler.rfile = io.BytesIO(b"{bo")
        self.assertIsNone(handler._read_json())
        self.assertEqual(handler._send_json.call_args.args[0], 400)

    def test_read_json_rejects_oversized_body(self):
        handler = ApiHandler.__new__(ApiHandler)
        handler.headers = {"Content-Length": str(1024 * 1024 + 1)}
        handler.rfile = mock.Mock()
        handler._send_json = mock.Mock()
        self.assertIsNone(handler._read_json())
        self.assertEqual(handler._send_json.call_args.args[0], 413)


class ApiTokenPairingTests(unittest.TestCase):
    def make_handler(self, path: str, manager, headers=None) -> ApiHandler:
        handler = ApiHandler.__new__(ApiHandler)
        handler.path = path
        handler.headers = dict(headers or {})
        handler.manager = manager
        handler._check_host = lambda: True
        handler._check_origin = lambda: True
        handler._check_rate_limit = lambda: True
        handler._send_json = mock.Mock()
        handler._send_html = mock.Mock()
        return handler

    @staticmethod
    def config(token: str):
        return SimpleNamespace(
            get=lambda key, default=None: token if key == "api_token" else default
        )

    def health_manager(self, token: str):
        return SimpleNamespace(
            config=self.config(token),
            health=mock.Mock(
                return_value={
                    "ok": True,
                    "version": "1.18.1",
                    "token_required": bool(token),
                }
            ),
        )

    def test_health_reports_pairing_state_without_leaking_token(self):
        secret = "gizli-token-123456"
        manager = self.health_manager(secret)
        handler = self.make_handler("/api/health", manager)
        handler.do_GET()
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["token_required"])
        self.assertFalse(payload["token_ok"])
        self.assertNotIn(secret, str(payload))

        paired = self.make_handler(
            "/api/health", manager, {"X-Abrek-Token": secret}
        )
        paired.do_GET()
        _, payload = paired._send_json.call_args.args
        self.assertTrue(payload["token_ok"])
        self.assertNotIn(secret, str(payload))

        legacy = self.make_handler("/api/health", self.health_manager(""))
        legacy.do_GET()
        _, payload = legacy._send_json.call_args.args
        self.assertTrue(payload["token_required"])
        self.assertFalse(payload["token_ok"])

    def test_health_payload_is_minimized_to_whitelist(self):
        manager = SimpleNamespace(
            config=self.config("dogru-token-123"),
            health=mock.Mock(
                return_value={
                    "ok": True,
                    "app": "VideoAvci",
                    "version": "1.18.1",
                    "ytdlp": "2026.12.12",
                    "api": "http://127.0.0.1:8765",
                    "download_dir": "/home/user/Downloads/VideoAvci",
                    "capture_paused": True,
                    "token_required": True,
                    "active": 3,
                    "secret_debug": "leak",
                }
            ),
        )
        handler = self.make_handler("/api/health", manager)
        handler.do_GET()
        _, payload = handler._send_json.call_args.args
        self.assertEqual(
            set(payload),
            {"ok", "app", "version", "token_required", "token_ok"},
        )
        self.assertNotIn("download_dir", str(payload))
        self.assertNotIn("ytdlp", str(payload))
        self.assertNotIn("secret_debug", str(payload))

    def test_health_rejects_wrong_token_in_pairing_state(self):
        manager = self.health_manager("dogru-token-123")
        handler = self.make_handler(
            "/api/health", manager, {"X-Abrek-Token": "yanlis-token"}
        )
        handler.do_GET()
        _, payload = handler._send_json.call_args.args
        self.assertTrue(payload["token_required"])
        self.assertFalse(payload["token_ok"])

    def test_post_requires_token_when_configured(self):
        token = "dogru-token-123"
        task = DownloadTask(url="https://x.test/a.mp4")
        manager = SimpleNamespace(
            config=self.config(token),
            add_url=mock.Mock(return_value=(task, False)),
        )
        handler = self.make_handler("/api/download", manager)
        handler._read_json = lambda: {"url": task.url}
        handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args[0], 403)
        manager.add_url.assert_not_called()

        paired = self.make_handler(
            "/api/download", manager, {"X-Abrek-Token": token}
        )
        paired._read_json = lambda: {"url": task.url}
        paired.do_POST()
        status, payload = paired._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        manager.add_url.assert_called_once()

    def test_delete_requires_token_when_configured(self):
        token = "dogru-token-123"
        manager = SimpleNamespace(
            config=self.config(token),
            clear_captures=mock.Mock(),
        )
        handler = self.make_handler("/api/captures", manager)
        handler.do_DELETE()
        self.assertEqual(handler._send_json.call_args.args[0], 403)
        manager.clear_captures.assert_not_called()

        paired = self.make_handler(
            "/api/captures", manager, {"X-Abrek-Token": token}
        )
        paired.do_DELETE()
        self.assertEqual(paired._send_json.call_args.args[0], 200)
        manager.clear_captures.assert_called_once()

    def test_legacy_empty_token_is_fail_closed(self):
        task = DownloadTask(url="https://x.test/a.mp4")
        manager = SimpleNamespace(
            config=self.config(""),
            add_url=mock.Mock(return_value=(task, False)),
        )
        handler = self.make_handler("/api/download", manager)
        handler._read_json = lambda: {"url": task.url}
        handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args[0], 403)
        manager.add_url.assert_not_called()


class PriorityApiTests(unittest.TestCase):
    def test_priority_action_updates_and_returns_task(self):
        task = DownloadTask(url="https://x.test/a.mp4", priority="normal")

        def set_priority(task_id, priority):
            task.priority = priority
            return priority in {"low", "normal", "high"}

        manager = SimpleNamespace(
            get_task=mock.Mock(return_value=task),
            set_priority=mock.Mock(side_effect=set_priority),
        )
        handler = ApiHandler.__new__(ApiHandler)
        handler.path = f"/api/tasks/{task.id}/priority"
        handler.headers = {}
        handler.manager = manager
        handler._check_host = lambda: True
        handler._check_origin = lambda: True
        handler._check_rate_limit = lambda: True
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {"priority": "high"}
        handler._send_json = mock.Mock()
        handler.do_POST()
        manager.set_priority.assert_called_once_with(task.id, "high")
        status, payload = handler._send_json.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["priority"], "high")
        self.assertEqual(payload["task"]["priority_label"], "Yüksek")

    def test_priority_action_rejects_invalid_value(self):
        task = DownloadTask(url="https://x.test/a.mp4")
        manager = SimpleNamespace(
            get_task=mock.Mock(return_value=task),
            set_priority=mock.Mock(return_value=False),
        )
        handler = ApiHandler.__new__(ApiHandler)
        handler.path = f"/api/tasks/{task.id}/priority"
        handler.headers = {}
        handler.manager = manager
        handler._check_host = lambda: True
        handler._check_origin = lambda: True
        handler._check_rate_limit = lambda: True
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {"priority": "acil"}
        handler._send_json = mock.Mock()
        handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args[0], 400)

    def test_download_endpoint_forwards_priority(self):
        task = DownloadTask(url="https://x.test/a.mp4", priority="high")
        manager = SimpleNamespace(add_url=mock.Mock(return_value=(task, False)))
        handler = ApiHandler.__new__(ApiHandler)
        handler.path = "/api/download"
        handler.headers = {}
        handler.manager = manager
        handler._check_host = lambda: True
        handler._check_origin = lambda: True
        handler._check_rate_limit = lambda: True
        handler._token_allowed = lambda: True
        handler._read_json = lambda: {
            "url": "https://x.test/a.mp4",
            "priority": "high",
        }
        handler._send_json = mock.Mock()
        handler.do_POST()
        _, kwargs = manager.add_url.call_args
        self.assertEqual(kwargs.get("priority"), "high")


if __name__ == "__main__":
    unittest.main()
