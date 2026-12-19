"""SSRF koruması (netguard) birim testleri."""

from __future__ import annotations

import unittest
from unittest import mock

from core.netguard import (
    BlockedUrlError,
    host_blocked,
    open_safe,
    safe_get,
    url_allowed,
    validate_url,
)


class FakeResponse:
    def __init__(self, url: str, status: int = 200, headers=None):
        self.url = url
        self.status_code = status
        self.headers = headers or {}
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class NetguardTests(unittest.TestCase):
    def test_blocks_localhost_and_private_targets(self):
        blocked = [
            "http://localhost/a.mp4",
            "http://LOCALHOST:8080/a.mp4",
            "http://localhost./a.mp4",
            "http://sub.localhost/a.mp4",
            "http://127.0.0.1/a.mp4",
            "http://127.1.2.3/a.mp4",
            "http://10.0.0.5/a.mp4",
            "http://192.168.1.20/a.mp4",
            "http://172.16.0.1/a.mp4",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/a.mp4",
            "http://[fc00::1]/a.mp4",
            "http://[fe80::1]/a.mp4",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://router.local/a.mp4",
            "http://nas.internal/a.mp4",
            "http://0.0.0.0/a.mp4",
            "http://100.64.0.1/a.mp4",
        ]
        for url in blocked:
            with self.subTest(url=url):
                self.assertFalse(url_allowed(url, resolve=False))
                with self.assertRaises(BlockedUrlError):
                    validate_url(url, resolve=False)

    def test_allows_public_ip_literal(self):
        url = "https://93.184.216.34/video.mp4"
        self.assertEqual(validate_url(url), url)
        self.assertTrue(url_allowed(url, resolve=True))

    def test_rejects_non_http_and_missing_host(self):
        for url in (
            "",
            "file:///etc/passwd",
            "ftp://example.com/a.mp4",
            "javascript:alert(1)",
            "https:///a.mp4",
        ):
            with self.subTest(url=url):
                with self.assertRaises(BlockedUrlError):
                    validate_url(url, resolve=False)

    def test_allow_private_flag_relaxes_check(self):
        for url in (
            "http://192.168.1.10/video.mp4",
            "http://localhost:8080/video.mp4",
        ):
            with self.subTest(url=url):
                self.assertEqual(validate_url(url, allow_private=True), url)
                self.assertTrue(url_allowed(url, allow_private=True))

    def test_dns_resolution_is_checked(self):
        with mock.patch(
            "core.netguard._resolve_host", return_value=["127.0.0.1"]
        ):
            self.assertTrue(host_blocked("rebind.example", resolve=True))
            self.assertFalse(host_blocked("rebind.example", resolve=False))
            self.assertFalse(url_allowed("https://rebind.example/v.mp4"))
        with mock.patch(
            "core.netguard._resolve_host", return_value=["93.184.216.34"]
        ):
            self.assertTrue(url_allowed("https://public.example/v.mp4"))

    def test_dns_with_mixed_public_and_private_is_blocked(self):
        with mock.patch(
            "core.netguard._resolve_host",
            return_value=["93.184.216.34", "10.0.0.7"],
        ):
            self.assertTrue(host_blocked("mixed.example", resolve=True))

    def test_empty_host_is_blocked(self):
        for value in ("", None, "   ", "[]"):
            with self.subTest(value=value):
                self.assertTrue(host_blocked(value, resolve=False))

    def test_unresolvable_hostname_is_blocked_fail_closed(self):
        with mock.patch("core.netguard._resolve_host", return_value=[]):
            self.assertTrue(host_blocked("unknown.example", resolve=True))
            self.assertTrue(host_blocked("unknown.example", resolve=False) is False)
            self.assertFalse(url_allowed("https://unknown.example/v.mp4"))


class OpenSafeRedirectTests(unittest.TestCase):
    def test_initial_private_target_is_blocked_without_request(self):
        session = mock.Mock()
        with self.assertRaises(BlockedUrlError):
            open_safe(session, "get", "http://127.0.0.1/secret")
        session.get.assert_not_called()

    def test_public_redirect_is_followed_manually(self):
        session = mock.Mock()
        first = FakeResponse(
            "https://public.test/start",
            status=302,
            headers={"Location": "/final.mp4"},
        )
        second = FakeResponse(
            "https://public.test/final.mp4", status=200
        )
        session.get.side_effect = [first, second]
        with mock.patch("core.netguard._resolve_host", return_value=["93.184.216.34"]):
            response = open_safe(
                session,
                "get",
                "https://public.test/start",
                allow_private=False,
            )
        self.assertIs(response, second)
        self.assertTrue(first.closed)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(session.get.call_args_list[0].args[0], "https://public.test/start")
        self.assertEqual(session.get.call_args_list[1].args[0], "https://public.test/final.mp4")
        for call in session.get.call_args_list:
            self.assertIs(call.kwargs["allow_redirects"], False)

    def test_redirect_to_private_target_is_blocked(self):
        session = mock.Mock()
        first = FakeResponse(
            "https://public.test/start",
            status=302,
            headers={"Location": "http://127.0.0.1/secret"},
        )
        session.get.return_value = first
        with mock.patch("core.netguard._resolve_host", return_value=["93.184.216.34"]):
            with self.assertRaises(BlockedUrlError):
                open_safe(session, "get", "https://public.test/start")
        self.assertEqual(session.get.call_count, 1)
        self.assertTrue(first.closed)

    def test_redirect_loop_is_rejected(self):
        session = mock.Mock()
        first = FakeResponse(
            "https://public.test/start",
            status=302,
            headers={"Location": "https://public.test/start"},
        )
        session.get.return_value = first
        with mock.patch("core.netguard._resolve_host", return_value=["93.184.216.34"]):
            with self.assertRaises(BlockedUrlError):
                open_safe(session, "get", "https://public.test/start")
        self.assertEqual(session.get.call_count, 1)

    def test_safe_get_supports_magicmock_context_manager(self):
        session = mock.Mock()
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.url = "https://public.test/video.mp4"
        response.headers = {"Content-Type": "video/mp4"}
        session.get.return_value = response
        with mock.patch("core.netguard._resolve_host", return_value=["93.184.216.34"]):
            with safe_get(session, "https://public.test/video.mp4") as entered:
                self.assertIs(entered, response)
        self.assertIs(session.get.call_args.kwargs["allow_redirects"], False)

    def test_unsupported_method_is_rejected(self):
        with self.assertRaises(ValueError):
            open_safe(mock.Mock(), "post", "https://public.test/")


if __name__ == "__main__":
    unittest.main()
