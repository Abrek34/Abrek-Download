"""Filtreli loopback guard proxy ve alt süreç ortamı regresyon testleri."""

from __future__ import annotations

import base64
import http.server
import io
import os
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.guard_proxy import (
    GuardProxy,
    GuardProxyError,
    _parse_host_port,
    _split_proxy_url,
    running_guard_proxy,
    safe_subprocess_env,
)
from core.netguard import BlockedUrlError


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802 - http.server API
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "method": "GET",
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )
        body = b"hello-from-origin"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@contextmanager
def _local_http_server(*, tls: bool = False):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RecordingHandler)
    server.daemon_threads = True
    server.requests = []  # type: ignore[attr-defined]
    tempdir = None
    if tls:
        tempdir = tempfile.TemporaryDirectory()
        cert = Path(tempdir.name) / "cert.pem"
        key = Path(tempdir.name) / "key.pem"
        config = Path(tempdir.name) / "server.cnf"
        config.write_text(
            "[req]\ndistinguished_name = dn\nx509_extensions = v3_req\n"
            "prompt = no\n[dn]\nCN = 127.0.0.1\n[v3_req]\n"
            "basicConstraints = CA:FALSE\nkeyUsage = digitalSignature,keyEncipherment\n"
            "extendedKeyUsage = serverAuth\nsubjectAltName = IP:127.0.0.1\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                shutil.which("openssl") or "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "1",
                "-sha256",
                "-config",
                str(config),
            ],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            server.server_close()
            tempdir.cleanup()
            raise RuntimeError(
                "test cert failed: " + result.stderr.decode("utf-8", "replace")
            )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        if tempdir is not None:
            tempdir.cleanup()


class _WavHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802 - http.server API
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "method": "GET",
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )
        body = self.server.payload  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@contextmanager
def _local_https_wav_server(payload: bytes):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _WavHandler)
    server.daemon_threads = True
    server.payload = payload  # type: ignore[attr-defined]
    server.requests = []  # type: ignore[attr-defined]
    tempdir = tempfile.TemporaryDirectory()
    cert = Path(tempdir.name) / "cert.pem"
    key = Path(tempdir.name) / "key.pem"
    config = Path(tempdir.name) / "server.cnf"
    config.write_text(
        "[req]\ndistinguished_name = dn\nx509_extensions = v3_req\n"
        "prompt = no\n[dn]\nCN = 127.0.0.1\n[v3_req]\n"
        "basicConstraints = CA:FALSE\nkeyUsage = digitalSignature,keyEncipherment\n"
        "extendedKeyUsage = serverAuth\nsubjectAltName = IP:127.0.0.1\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            shutil.which("openssl") or "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-sha256",
            "-config",
            str(config),
        ],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        server.server_close()
        tempdir.cleanup()
        raise RuntimeError(
            "test cert failed: " + result.stderr.decode("utf-8", "replace")
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        tempdir.cleanup()


class _UpstreamProxyHandler(socketserver.StreamRequestHandler):
    def handle(self):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.connection.recv(4096)
            if not chunk:
                return
            data += chunk
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
        lines = head.split("\r\n")
        first = lines[0]
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        self.server.requests.append(  # type: ignore[attr-defined]
            {"line": first, "headers": headers}
        )
        if first.upper().startswith("CONNECT "):
            if getattr(self.server, "reject_connect", False):
                self.connection.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"
                )
            else:
                self.connection.sendall(
                    b"HTTP/1.1 200 Connection Established\r\n\r\nTUNNEL-OK"
                )
            return
        body = b"UPSTREAM-OK"
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
            b"Connection: close\r\n\r\n" + body
        )
        self.connection.sendall(response)


@contextmanager
def _upstream_proxy_server(*, reject_connect: bool = False):
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server(("127.0.0.1", 0), _UpstreamProxyHandler)
    server.requests = []  # type: ignore[attr-defined]
    server.reject_connect = reject_connect  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _recv_headers(sock: socket.socket) -> tuple[bytes, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def _recv_all(sock: socket.socket, initial: bytes = b"") -> bytes:
    chunks = [initial] if initial else []
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _proxy_http(proxy: GuardProxy, request: bytes, timeout: float = 10.0) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=timeout) as sock:
        sock.sendall(request)
        return _recv_all(sock)


def _status_line(response: bytes) -> str:
    return response.split(b"\r\n", 1)[0].decode("latin-1", "replace")


class GuardProxyLifecycleTests(unittest.TestCase):
    def test_url_before_start_raises(self):
        proxy = GuardProxy()
        with self.assertRaises(GuardProxyError):
            _ = proxy.url
        with self.assertRaises(GuardProxyError):
            _ = proxy.port

    def test_invalid_upstream_proxy_is_rejected(self):
        with self.assertRaises(GuardProxyError):
            GuardProxy(upstream_proxy="http://")
        self.assertEqual(_split_proxy_url("127.0.0.1:1080")["port"], 1080)
        self.assertEqual(_split_proxy_url("socks5://u:p@127.0.0.1")["port"], 1080)
        self.assertEqual(_parse_host_port("[::1]:8080", 80), ("::1", 8080))

    def test_running_guard_proxy_context_starts_and_closes(self):
        with running_guard_proxy(allow_private=True) as proxy:
            self.assertTrue(proxy.url.startswith("http://127.0.0.1:"))
        with self.assertRaises(GuardProxyError):
            _ = proxy.url


class GuardProxyHttpTests(unittest.TestCase):
    def test_plain_http_forwards_and_injects_headers_overriding_client(self):
        with _local_http_server() as server:
            port = server.server_address[1]
            provider_calls = []

            def provider(url):
                provider_calls.append(url)
                return {
                    "Referer": "https://site.test/watch?id=1",
                    "Cookie": "session=GOOD",
                }

            with GuardProxy(
                allow_private=True,
                header_provider=provider,
            ) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        f"GET http://127.0.0.1:{port}/video.mp4?x=1 HTTP/1.1\r\n"
                        "Host: evil.test\r\n"
                        "Cookie: session=EVIL\r\n"
                        "Referer: https://evil.test/\r\n"
                        "Connection: keep-alive\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertIn(b"HTTP/1.1 200", response)
        self.assertIn(b"hello-from-origin", response)
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["path"], "/video.mp4?x=1")
        headers = request["headers"]
        self.assertEqual(headers.get("cookie"), "session=GOOD")
        self.assertEqual(headers.get("referer"), "https://site.test/watch?id=1")
        self.assertEqual(
            headers.get("host"), f"127.0.0.1:{port}"
        )
        self.assertEqual(
            provider_calls,
            [f"http://127.0.0.1:{port}/video.mp4?x=1"],
        )

    def test_relative_form_request_uses_host_header_and_forces_host(self):
        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(allow_private=True) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        f"GET /rel?q=1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                        "X-Test: yes\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertIn(b"HTTP/1.1 200", response)
        self.assertEqual(server.requests[0]["path"], "/rel?q=1")
        self.assertEqual(server.requests[0]["headers"].get("host"), f"127.0.0.1:{port}")
        self.assertEqual(server.requests[0]["headers"].get("x-test"), "yes")

    def test_literal_private_target_is_blocked_without_connecting(self):
        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(allow_private=False) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        f"GET http://127.0.0.1:{port}/secret HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertTrue(_status_line(response).startswith("HTTP/1.1 403"))
        self.assertEqual(server.requests, [])

    def test_dns_failure_blocks_closed_without_connecting(self):
        def failing_resolver(host, allow_private=False):
            raise BlockedUrlError("blocked")

        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(
                allow_private=True, resolver=failing_resolver
            ) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        f"GET http://does-not-resolve.test:{port}/ HTTP/1.1\r\n"
                        f"Host: does-not-resolve.test:{port}\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertTrue(_status_line(response).startswith("HTTP/1.1 403"))
        self.assertEqual(server.requests, [])

    def test_resolved_address_is_pinned_and_resolver_runs_once(self):
        resolver_calls = []
        connect_calls = []
        original_connect = socket.create_connection

        def resolver(host, allow_private=False):
            resolver_calls.append((host, allow_private))
            return ["127.0.0.1"]

        def recording_connect(address, *args, **kwargs):
            connect_calls.append(address)
            return original_connect(address, *args, **kwargs)

        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(
                allow_private=False, resolver=resolver
            ) as proxy:
                with mock.patch(
                    "core.guard_proxy.socket.create_connection",
                    side_effect=recording_connect,
                ):
                    response = _proxy_http(
                        proxy,
                        (
                            f"GET http://rebind.test:{port}/pinned HTTP/1.1\r\n"
                            f"Host: rebind.test:{port}\r\n\r\n"
                        ).encode("ascii"),
                    )
        self.assertIn(b"HTTP/1.1 200", response)
        self.assertEqual(resolver_calls, [("rebind.test", False)])
        target_connects = [call for call in connect_calls if call[1] == port]
        self.assertEqual(target_connects, [("127.0.0.1", port)])
        self.assertEqual(server.requests[0]["headers"].get("host"), f"rebind.test:{port}")

    def test_connect_tunnel_to_allowed_local_target(self):
        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(allow_private=True) as proxy:
                with socket.create_connection(
                    ("127.0.0.1", proxy.port), timeout=10
                ) as sock:
                    sock.sendall(
                        (
                            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{port}\r\n\r\n"
                        ).encode("ascii")
                    )
                    head, rest = _recv_headers(sock)
                    self.assertTrue(head.startswith(b"HTTP/1.1 200"))
                    sock.sendall(
                        (
                            f"GET /tunnel HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                            "Connection: close\r\n\r\n"
                        ).encode("ascii")
                    )
                    body = _recv_all(sock, rest)
        self.assertIn(b"HTTP/1.1 200", body)
        self.assertIn(b"hello-from-origin", body)
        self.assertEqual(server.requests[0]["path"], "/tunnel")

    def test_connect_to_private_target_is_blocked(self):
        with _local_http_server() as server:
            port = server.server_address[1]
            with GuardProxy(allow_private=False) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertTrue(_status_line(response).startswith("HTTP/1.1 403"))
        self.assertEqual(server.requests, [])

    def test_malformed_requests_are_rejected(self):
        with GuardProxy(allow_private=True) as proxy:
            missing_host = _proxy_http(proxy, b"GET / HTTP/1.1\r\n\r\n")
            bad_connect = _proxy_http(
                proxy, b"CONNECT bad:port HTTP/1.1\r\nHost: bad:port\r\n\r\n"
            )
        self.assertTrue(_status_line(missing_host).startswith("HTTP/1.1 400"))
        self.assertTrue(_status_line(bad_connect).startswith("HTTP/1.1 400"))

    def test_header_provider_sanitizes_crlf_and_bad_names(self):
        proxy = GuardProxy(
            header_provider=lambda _url: {
                "Referer": "ok\r\nX-Evil: 1",
                "Bad\r\nName": "value",
                "X-Good": "  trimmed  ",
                "": "empty-name",
                "X-Empty": "   ",
            }
        )
        injected = proxy._injected_headers("http://example.test/")
        self.assertEqual(
            injected,
            [("Referer", "ok  X-Evil: 1"), ("X-Good", "trimmed")],
        )


class GuardProxyUpstreamTests(unittest.TestCase):
    def test_http_upstream_absolute_form_and_credentials(self):
        def resolver(host, allow_private=False):
            return ["93.184.216.34"]

        with _upstream_proxy_server() as upstream:
            up_port = upstream.server_address[1]
            with GuardProxy(
                allow_private=False,
                upstream_proxy=f"http://user:pass@127.0.0.1:{up_port}",
                resolver=resolver,
                header_provider=lambda _url: {
                    "Referer": "https://ref.test/",
                    "Cookie": "session=GOOD",
                },
            ) as proxy:
                response = _proxy_http(
                    proxy,
                    (
                        "GET http://cdn.test/video.m3u8?token=abc HTTP/1.1\r\n"
                        "Host: spoofed.test\r\n"
                        "Cookie: evil=1\r\n\r\n"
                    ).encode("ascii"),
                )
        self.assertIn(b"UPSTREAM-OK", response)
        self.assertEqual(len(upstream.requests), 1)
        request = upstream.requests[0]
        self.assertEqual(
            request["line"],
            "GET http://cdn.test/video.m3u8?token=abc HTTP/1.1",
        )
        self.assertEqual(request["headers"].get("host"), "cdn.test")
        self.assertEqual(request["headers"].get("referer"), "https://ref.test/")
        expected_auth = "Basic " + base64.b64encode(b"user:pass").decode("ascii")
        self.assertEqual(request["headers"].get("proxy-authorization"), expected_auth)
        self.assertEqual(request["headers"].get("cookie"), "session=GOOD")

    def test_http_upstream_connect_tunnel_success(self):
        def resolver(host, allow_private=False):
            return ["93.184.216.34"]

        with _upstream_proxy_server() as upstream:
            up_port = upstream.server_address[1]
            with GuardProxy(
                allow_private=False,
                upstream_proxy=f"http://user:pass@127.0.0.1:{up_port}",
                resolver=resolver,
            ) as proxy:
                response = _proxy_http(
                    proxy,
                    b"CONNECT cdn.test:443 HTTP/1.1\r\nHost: cdn.test:443\r\n\r\n",
                )
        self.assertEqual(len(upstream.requests), 1)
        request = upstream.requests[0]
        self.assertEqual(request["line"], "CONNECT cdn.test:443 HTTP/1.1")
        expected_auth = "Basic " + base64.b64encode(b"user:pass").decode("ascii")
        self.assertEqual(request["headers"].get("proxy-authorization"), expected_auth)
        self.assertIn(b"HTTP/1.1 200 Connection Established", response)
        self.assertIn(b"TUNNEL-OK", response)

    def test_socks_upstream_uses_pinned_ip_credentials_and_rdns(self):
        calls = {}

        class FakeSocks:
            SOCKS5 = 5
            SOCKS4 = 4
            SOCKS4A = 44

            @staticmethod
            def create_connection(address, **kwargs):
                calls["address"] = address
                calls["kwargs"] = kwargs
                return mock.Mock()

        with GuardProxy(
            allow_private=False,
            upstream_proxy="socks5h://user:pass@proxy.test:1080",
            resolver=lambda host, allow_private=False: ["93.184.216.34"],
        ) as proxy:
            with mock.patch.dict(sys.modules, {"socks": FakeSocks}):
                sock = proxy._connect_pinned("cdn.test", 443)
        self.assertIsNotNone(sock)
        self.assertEqual(calls["address"], ("93.184.216.34", 443))
        kwargs = calls["kwargs"]
        self.assertEqual(kwargs["proxy_type"], FakeSocks.SOCKS5)
        self.assertEqual(kwargs["proxy_addr"], "proxy.test")
        self.assertEqual(kwargs["proxy_port"], 1080)
        self.assertTrue(kwargs["proxy_rdns"])
        self.assertEqual(kwargs["username"], "user")
        self.assertEqual(kwargs["password"], "pass")

    def test_http_upstream_connect_rejection_returns_403(self):
        def resolver(host, allow_private=False):
            return ["93.184.216.34"]

        with _upstream_proxy_server(reject_connect=True) as upstream:
            up_port = upstream.server_address[1]
            with GuardProxy(
                allow_private=False,
                upstream_proxy=f"http://127.0.0.1:{up_port}",
                resolver=resolver,
            ) as proxy:
                response = _proxy_http(
                    proxy,
                    b"CONNECT cdn.test:443 HTTP/1.1\r\nHost: cdn.test:443\r\n\r\n",
                )
        self.assertTrue(_status_line(response).startswith("HTTP/1.1 403"))
        self.assertEqual(len(upstream.requests), 1)


@unittest.skipUnless(shutil.which("openssl"), "openssl gerekli")
class GuardProxyMitmTests(unittest.TestCase):
    def test_https_mitm_injects_headers_and_ca_verifies(self):
        with _local_http_server(tls=True) as server:
            port = server.server_address[1]
            with GuardProxy(
                allow_private=True,
                ssl_verify=False,
                enable_mitm=True,
                header_provider=lambda _url: {
                    "Referer": "https://site.test/watch?token=SECRET",
                    "Cookie": "session=GOOD",
                },
            ) as proxy:
                ca_file = proxy.ensure_ca()
                self.assertTrue(Path(ca_file).is_file())
                ca_dir = Path(ca_file).parent
                with socket.create_connection(
                    ("127.0.0.1", proxy.port), timeout=10
                ) as sock:
                    sock.sendall(
                        (
                            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{port}\r\n\r\n"
                        ).encode("ascii")
                    )
                    head, rest = _recv_headers(sock)
                    self.assertTrue(head.startswith(b"HTTP/1.1 200"))
                    self.assertEqual(rest, b"")
                    context = ssl.create_default_context(cafile=ca_file)
                    with context.wrap_socket(
                        sock, server_hostname="127.0.0.1"
                    ) as tls_sock:
                        tls_sock.sendall(
                            (
                                f"GET /secure HTTP/1.1\r\n"
                                f"Host: evil.test\r\n"
                                "Cookie: session=EVIL\r\n"
                                "Referer: https://evil.test/\r\n"
                                "Connection: close\r\n\r\n"
                            ).encode("ascii")
                        )
                        response = _recv_all(tls_sock)
            self.assertFalse(ca_dir.exists())
        self.assertIn(b"HTTP/1.1 200", response)
        self.assertIn(b"hello-from-origin", response)
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["path"], "/secure")
        headers = request["headers"]
        self.assertEqual(headers.get("cookie"), "session=GOOD")
        self.assertEqual(
            headers.get("referer"), "https://site.test/watch?token=SECRET"
        )
        self.assertEqual(headers.get("host"), f"127.0.0.1:{port}")

    def test_https_mitm_respects_upstream_ssl_verify(self):
        with _local_http_server(tls=True) as server:
            port = server.server_address[1]
            with GuardProxy(
                allow_private=True,
                ssl_verify=True,
                enable_mitm=True,
                header_provider=lambda _url: {"Referer": "https://site.test/"},
            ) as proxy:
                ca_file = proxy.ensure_ca()
                with socket.create_connection(
                    ("127.0.0.1", proxy.port), timeout=10
                ) as sock:
                    sock.sendall(
                        (
                            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{port}\r\n\r\n"
                        ).encode("ascii")
                    )
                    head, _rest = _recv_headers(sock)
                    self.assertTrue(head.startswith(b"HTTP/1.1 200"))
                    context = ssl.create_default_context(cafile=ca_file)
                    with context.wrap_socket(
                        sock, server_hostname="127.0.0.1"
                    ) as tls_sock:
                        tls_sock.sendall(
                            (
                                f"GET /secure HTTP/1.1\r\n"
                                f"Host: 127.0.0.1:{port}\r\n"
                                "Connection: close\r\n\r\n"
                            ).encode("ascii")
                        )
                        response = _recv_all(tls_sock)
        self.assertTrue(_status_line(response).startswith("HTTP/1.1 502"))
        self.assertEqual(server.requests, [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg gerekli")
    def test_ffmpeg_https_uses_guard_ca_and_injected_headers(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(b"\x00\x00" * 1600)
        payload = buffer.getvalue()
        with _local_https_wav_server(payload) as server:
            port = server.server_address[1]
            with GuardProxy(
                allow_private=True,
                ssl_verify=False,
                enable_mitm=True,
                header_provider=lambda _url: {
                    "Referer": "https://ref.test/watch?token=REF_SECRET",
                    "Cookie": "session=COOKIE_SECRET",
                },
            ) as proxy:
                ca_file = proxy.ensure_ca()
                ca_dir = Path(ca_file).parent
                cmd = [
                    shutil.which("ffmpeg"),
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-protocol_whitelist",
                    "http,https,tcp,tls,crypto,httpproxy",
                    "-http_proxy",
                    proxy.url,
                    "-ca_file",
                    ca_file,
                    "-i",
                    f"https://127.0.0.1:{port}/tone.wav",
                    "-f",
                    "null",
                    "-",
                ]
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=safe_subprocess_env(),
                )
            self.assertFalse(ca_dir.exists())
        self.assertEqual(result.returncode, 0, result.stderr[:500])
        self.assertEqual(len(server.requests), 1)
        headers = server.requests[0]["headers"]
        self.assertEqual(
            headers.get("referer"), "https://ref.test/watch?token=REF_SECRET"
        )
        self.assertEqual(headers.get("cookie"), "session=COOKIE_SECRET")


class SubprocessEnvTests(unittest.TestCase):
    def test_safe_subprocess_env_strips_proxy_variables(self):
        with mock.patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://user:secret@proxy.test:8080",
                "https_proxy": "http://user:secret@proxy.test:8080",
                "ALL_PROXY": "socks5://user:secret@proxy.test:1080",
                "FTP_PROXY": "http://proxy.test:21",
                "NO_PROXY": "localhost,127.0.0.1",
                "ABREK_TEST_KEEP": "kept",
            },
            clear=False,
        ):
            env = safe_subprocess_env({"ABREK_EXTRA": "1"})
        lowered = {key.lower() for key in env}
        for blocked in (
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "ftp_proxy",
            "no_proxy",
        ):
            self.assertNotIn(blocked, lowered)
        self.assertEqual(env.get("ABREK_TEST_KEEP"), "kept")
        self.assertEqual(env.get("ABREK_EXTRA"), "1")
        self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")


if __name__ == "__main__":
    unittest.main()
