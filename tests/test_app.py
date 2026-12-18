"""Uygulama yardımcıları: ikinci örnek URL kuyruğu ve köprü başlıkları."""

from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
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


if __name__ == "__main__":
    unittest.main()
