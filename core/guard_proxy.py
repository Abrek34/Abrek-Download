"""Alt süreçler için filtrelenmiş loopback HTTP/CONNECT proxy'si.

ffmpeg ve yt-dlp gibi alt süreçler kendi ağ isteklerini yapar; HLS/DASH
parçaları, yönlendirmeler veya manifest içindeki ikincil adresler doğrudan
özel ağlara yönelebilir. Bu proxy tüm bağlantıları tek noktadan geçirir,
her hedefi (DNS çözümü ve IP denetimiyle) doğrular, hedefi sabit çözülen
IP'ye bağlar ve istenirse HTTP başlıklarını (çerez/referer) alt sürecin
komut satırına koymadan enjekte eder.

HTTPS bağlantılarında başlık enjeksiyonu gerekiyorsa proxy, yerel olarak
ürettiği geçici bir CA sertifikasıyla TLS'i sonlandırır (MITM); ffmpeg'e
yalnızca bu CA dosyasının yolu verilir. Başlık enjeksiyonu gerekmiyorsa
CONNECT tüneli hedefe sabitlenmiş IP üzerinden şifreli olarak aktarılır.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import select
import shutil
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
from typing import Any, Callable, Iterator
from urllib.parse import unquote, urlsplit, urlunsplit

from .netguard import BlockedUrlError, resolve_safe_addresses

HeaderProvider = Callable[[str], dict[str, str]]

_MAX_HEADER_BYTES = 64 * 1024
_IO_TIMEOUT = 60.0
_HOP_HEADERS = {
    "connection",
    "proxy-connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class GuardProxyError(RuntimeError):
    pass


_PROXY_ENV_KEYS = {
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "ftp_proxy",
    "no_proxy",
}


def safe_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Alt sürece proxy kimlik bilgileri ve harici proxy değişkenleri sızdırmaz."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in _PROXY_ENV_KEYS
    }
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def _parse_host_port(value: str, default_port: int) -> tuple[str, int]:
    text = str(value or "").strip()
    if not text:
        raise GuardProxyError("empty host")
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise GuardProxyError("invalid ipv6 host")
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":"):
            port = int(rest[1:])
        else:
            port = default_port
    elif text.count(":") == 1:
        host, port_text = text.rsplit(":", 1)
        port = int(port_text)
    else:
        host = text
        port = default_port
    if not host or port <= 0 or port > 65535:
        raise GuardProxyError("invalid host or port")
    return host, port


def _split_proxy_url(proxy: str) -> dict[str, Any]:
    raw = str(proxy or "").strip()
    if not raw:
        return {}
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        port = int(parts.port or (443 if parts.scheme == "https" else 1080 if parts.scheme.startswith("socks") else 80))
    except (ValueError, TypeError) as exc:
        raise GuardProxyError("invalid upstream proxy") from exc
    if not host:
        raise GuardProxyError("invalid upstream proxy host")
    return {
        "scheme": (parts.scheme or "http").lower(),
        "host": host,
        "port": port,
        "username": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
    }


def _basic_auth(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


class GuardProxy:
    """Loopback üzerinde çalışan filtrelenmiş HTTP/CONNECT proxy'si."""

    def __init__(
        self,
        *,
        allow_private: bool = False,
        upstream_proxy: str = "",
        header_provider: HeaderProvider | None = None,
        ssl_verify: bool = True,
        enable_mitm: bool = False,
        resolver: Callable[..., list[str]] | None = None,
    ) -> None:
        self.allow_private = bool(allow_private)
        self.upstream = _split_proxy_url(upstream_proxy)
        self.header_provider = header_provider
        self.ssl_verify = bool(ssl_verify)
        self.enable_mitm = bool(enable_mitm)
        self.resolver = resolver or resolve_safe_addresses
        self._server: _ThreadingServer | None = None
        self._thread: threading.Thread | None = None
        self._temp_dir: str = ""
        self._ca_file: str = ""
        self._ca_key: str = ""
        self._ca_ready = False
        self._cert_lock = threading.Lock()
        self._cert_cache: dict[str, tuple[str, str]] = {}
        self._openssl = shutil.which("openssl") or ""

    # ---------------------------------------------------------------- lifecycle
    @property
    def url(self) -> str:
        if self._server is None:
            raise GuardProxyError("proxy not started")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def port(self) -> int:
        if self._server is None:
            raise GuardProxyError("proxy not started")
        return int(self._server.server_address[1])

    @property
    def ca_file(self) -> str:
        return self._ca_file

    def ensure_ca(self) -> str:
        """MITM için geçici yerel CA sertifikasını (gerekiyorsa) üretir."""
        self._ensure_ca()
        return self._ca_file

    def start(self) -> "GuardProxy":
        if self._server is not None:
            return self
        handler = self._make_handler()
        server = _ThreadingServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.guard = self
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="abrek-guard-proxy",
            daemon=True,
        )
        self._thread.start()
        return self

    def close(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        if self._temp_dir:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = ""
        self._ca_ready = False
        self._ca_file = ""
        self._ca_key = ""
        self._cert_cache.clear()

    def __enter__(self) -> "GuardProxy":
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ context
    def _make_handler(self):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                self.server.guard._handle_client(self.request)  # type: ignore[attr-defined]

        return Handler

    # --------------------------------------------------------------- certificate
    def _run_openssl(self, args: list[str]) -> None:
        if not self._openssl:
            raise GuardProxyError("openssl bulunamadı")
        try:
            result = subprocess.run(
                [self._openssl, *args],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise GuardProxyError("openssl çalıştırılamadı") from exc
        if result.returncode != 0:
            raise GuardProxyError(
                "openssl başarısız: " + result.stderr.decode("utf-8", "replace")[:200]
            )

    def _ensure_ca(self) -> None:
        if self._ca_ready:
            return
        if not self._openssl:
            raise GuardProxyError("HTTPS başlık enjeksiyonu için openssl gerekli")
        self._temp_dir = tempfile.mkdtemp(prefix="abrek-guard-ca-")
        try:
            os.chmod(self._temp_dir, 0o700)
        except OSError:
            pass
        ca_key = os.path.join(self._temp_dir, "ca.key")
        ca_pem = os.path.join(self._temp_dir, "ca.pem")
        config = os.path.join(self._temp_dir, "ca.cnf")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(
                "[req]\n"
                "distinguished_name = dn\n"
                "x509_extensions = v3_ca\n"
                "prompt = no\n"
                "[dn]\n"
                "CN = Abrek Download Local Guard\n"
                "O = Abrek Download\n"
                "[v3_ca]\n"
                "basicConstraints = critical,CA:TRUE\n"
                "keyUsage = critical,keyCertSign,cRLSign\n"
                "subjectKeyIdentifier = hash\n"
                "authorityKeyIdentifier = keyid:always\n"
            )
        os.chmod(config, 0o600)
        self._run_openssl(
            [
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                ca_key,
                "-out",
                ca_pem,
                "-days",
                "2",
                "-sha256",
                "-config",
                config,
            ]
        )
        for path in (ca_key, ca_pem, config):
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        self._ca_file = ca_pem
        self._ca_key = ca_key
        self._ca_ready = True

    def _leaf_certificate(self, host: str) -> tuple[str, str]:
        self._ensure_ca()
        with self._cert_lock:
            cached = self._cert_cache.get(host)
            if cached and os.path.exists(cached[0]) and os.path.exists(cached[1]):
                return cached
            digest = hashlib.sha256(host.encode("utf-8")).hexdigest()[:16]
            prefix = os.path.join(self._temp_dir, f"leaf-{digest}")
            key_path = prefix + ".key"
            csr_path = prefix + ".csr"
            pem_path = prefix + ".pem"
            ext_path = prefix + ".ext"
            try:
                ip_literal = True
                try:
                    import ipaddress

                    ipaddress.ip_address(host)
                except ValueError:
                    ip_literal = False
                san = f"{'IP' if ip_literal else 'DNS'}:{host}"
                with open(ext_path, "w", encoding="utf-8") as handle:
                    handle.write(
                        "basicConstraints=CA:FALSE\n"
                        "keyUsage=critical,digitalSignature,keyEncipherment\n"
                        "extendedKeyUsage=serverAuth\n"
                        "subjectKeyIdentifier=hash\n"
                        "authorityKeyIdentifier=keyid,issuer\n"
                        f"subjectAltName={san}\n"
                    )
                os.chmod(ext_path, 0o600)
                safe_cn = re.sub(r"[^A-Za-z0-9._:-]", "_", host)[:64] or "localhost"
                self._run_openssl(
                    [
                        "req",
                        "-new",
                        "-newkey",
                        "rsa:2048",
                        "-nodes",
                        "-keyout",
                        key_path,
                        "-out",
                        csr_path,
                        "-subj",
                        f"/CN={safe_cn}",
                    ]
                )
                self._run_openssl(
                    [
                        "x509",
                        "-req",
                        "-in",
                        csr_path,
                        "-CA",
                        self._ca_file,
                        "-CAkey",
                        self._ca_key,
                        "-CAcreateserial",
                        "-out",
                        pem_path,
                        "-days",
                        "2",
                        "-sha256",
                        "-extfile",
                        ext_path,
                    ]
                )
                for path in (key_path, pem_path):
                    try:
                        os.chmod(path, 0o600)
                    except OSError:
                        pass
            finally:
                for path in (csr_path, ext_path):
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
            self._cert_cache[host] = (pem_path, key_path)
            return pem_path, key_path

    # -------------------------------------------------------------- connections
    def _resolve(self, host: str) -> list[str]:
        try:
            addresses = self.resolver(host, allow_private=self.allow_private)
        except BlockedUrlError as exc:
            raise GuardProxyError("blocked target") from exc
        if not addresses:
            raise GuardProxyError("blocked target")
        return addresses

    def _connect_pinned(
        self,
        host: str,
        port: int,
        *,
        addresses: list[str] | None = None,
    ) -> socket.socket:
        """Hedefi doğrular, sabit çözülen IP'ye bağlanır; upstream proxy'yi zincirler.

        ``addresses`` önceden çözülmüş güvenli IP listesidir; verilmezse burada
        çözülür. Böylece aynı istekte DNS yeniden sorgusu (TOCTOU) yapılmaz.
        """
        if addresses is None:
            addresses = self._resolve(host)
        if not addresses:
            raise GuardProxyError("blocked target")
        pinned = addresses[0]
        upstream = self.upstream
        if not upstream:
            return socket.create_connection((pinned, port), timeout=_IO_TIMEOUT)
        scheme = upstream["scheme"]
        up_host = upstream["host"]
        up_port = upstream["port"]
        if scheme.startswith("socks"):
            try:
                import socks
            except Exception as exc:
                raise GuardProxyError("SOCKS proxy için PySocks gerekli") from exc
            proxy_type = {
                "socks5": socks.SOCKS5,
                "socks5h": socks.SOCKS5,
                "socks4": socks.SOCKS4,
                "socks4a": socks.SOCKS4,
            }.get(scheme, socks.SOCKS5)
            kwargs: dict[str, Any] = {
                "proxy_type": proxy_type,
                "proxy_addr": up_host,
                "proxy_port": up_port,
                "proxy_rdns": scheme.endswith("h") or scheme == "socks4a",
                "timeout": _IO_TIMEOUT,
            }
            if upstream["username"]:
                kwargs["username"] = upstream["username"]
                kwargs["password"] = upstream["password"]
            # Hedefi zaten yerelde çözdüğümüz için IP'ye bağlan.
            return socks.create_connection((pinned, port), **kwargs)
        if scheme != "http":
            raise GuardProxyError("desteklenmeyen proxy şeması")
        # HTTP upstream proxy: doğrudan proxy'ye bağlan. CONNECT/absolute-form
        # isteği çağıran tarafından hazırlanır.
        return socket.create_connection((up_host, up_port), timeout=_IO_TIMEOUT)

    def _upstream_connect(
        self,
        host: str,
        port: int,
        *,
        addresses: list[str] | None = None,
    ) -> tuple[socket.socket, bytes]:
        """Hedef için tünel açar; HTTP upstream proxy varsa CONNECT zincirler.

        Upstream proxy yanıtıyla aynı pakette gelebilecek erken hedef
        baytları kaybolmasın diye ``(soket, artakalan_baytlar)`` döner.
        """
        sock = self._connect_pinned(host, port, addresses=addresses)
        leftovers = b""
        upstream = self.upstream
        if upstream and upstream["scheme"] == "http":
            lines = [
                f"CONNECT {_bracket_host(host)}:{port} HTTP/1.1",
                f"Host: {_bracket_host(host)}:{port}",
            ]
            if upstream["username"]:
                lines.append(
                    "Proxy-Authorization: "
                    + _basic_auth(upstream["username"], upstream["password"])
                )
            lines.extend(["", ""])
            sock.sendall("\r\n".join(lines).encode("latin-1", "replace"))
            data = b""
            while b"\r\n\r\n" not in data and len(data) < _MAX_HEADER_BYTES:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            head, marker, leftovers = data.partition(b"\r\n\r\n")
            if not marker:
                leftovers = b""
            status_line = head.split(b"\r\n", 1)[0]
            match = re.match(rb"HTTP/\d(?:\.\d)?\s+(\d+)", status_line)
            if not match or int(match.group(1)) != 200:
                try:
                    sock.close()
                except OSError:
                    pass
                raise GuardProxyError("upstream CONNECT reddedildi")
        return sock, leftovers

    # ----------------------------------------------------------------- headers
    def _injected_headers(self, url: str) -> list[tuple[str, str]]:
        provider = self.header_provider
        if provider is None:
            return []
        try:
            values = provider(url) or {}
        except Exception:
            return []
        if not isinstance(values, dict):
            return []
        result: list[tuple[str, str]] = []
        for key, value in values.items():
            name = str(key or "").strip()
            text = str(value or "").strip()
            if not name or not text or any(c in name for c in "\r\n:"):
                continue
            text = text.replace("\r", " ").replace("\n", " ")
            result.append((name, text))
        return result

    @staticmethod
    def _read_request(
        sock: socket.socket,
    ) -> tuple[str, str, str, list[tuple[str, str]], bytes] | None:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(8192)
            if not chunk:
                return None
            data += chunk
            if len(data) > _MAX_HEADER_BYTES:
                return None
        head, _, rest = data.partition(b"\r\n\r\n")
        # Başlık sonrası ilk baytlar (gövde) kaybolmasın diye çağırana
        # geri gönderilir; basitlik için bu istemciler gövdeyi ayrı gönderir,
        # ancak yine de varsa soket tamponunda bırakılamaz. Bu yüzden
        # prebuffer'ı çağıranın relay'ine ekleriz.
        text = head.decode("iso-8859-1", "replace")
        lines = text.split("\r\n")
        if not lines:
            return None
        parts = lines[0].split(" ", 2)
        if len(parts) != 3:
            return None
        method, target, version = parts
        headers: list[tuple[str, str]] = []
        for line in lines[1:]:
            if not line or ":" not in line:
                continue
            name, value = line.split(":", 1)
            headers.append((name.strip(), value.strip()))
        return method, target, version, headers, rest

    def _rewrite_headers(
        self,
        headers: list[tuple[str, str]],
        *,
        url: str,
        absolute_request_target: bool = False,
        add_proxy_auth: bool = False,
    ) -> list[tuple[str, str]]:
        injected = self._injected_headers(url)
        overridden = {name.lower() for name, _ in injected}
        overridden.update(_HOP_HEADERS)
        rewritten: list[tuple[str, str]] = []
        for name, value in headers:
            lower = name.lower()
            if lower in overridden:
                continue
            rewritten.append((name, value))
        if add_proxy_auth and self.upstream.get("username"):
            rewritten.append(
                (
                    "Proxy-Authorization",
                    _basic_auth(
                        str(self.upstream.get("username") or ""),
                        str(self.upstream.get("password") or ""),
                    ),
                )
            )
        rewritten.extend(injected)
        rewritten.append(("Connection", "close"))
        rewritten.append(("Proxy-Connection", "close"))
        return rewritten

    @staticmethod
    def _send_error(sock: socket.socket, status: int, reason: str) -> None:
        response = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Length: 0\r\n"
            "Connection: close\r\n\r\n"
        ).encode("latin-1", "replace")
        try:
            sock.sendall(response)
        except OSError:
            pass

    # ---------------------------------------------------------------- handlers
    def _handle_client(self, client: socket.socket) -> None:
        upstream_sock: socket.socket | None = None
        try:
            client.settimeout(_IO_TIMEOUT)
            request = self._read_request(client)
            if request is None:
                return
            method, target, version, headers, prebuffer = request
            if method.upper() == "CONNECT":
                self._handle_connect(client, target, prebuffer)
                return
            self._handle_http(client, method, target, version, headers, prebuffer)
        except GuardProxyError:
            self._send_error(client, 403, "Forbidden")
        except Exception:
            self._send_error(client, 502, "Bad Gateway")
        finally:
            try:
                client.close()
            except OSError:
                pass
            if upstream_sock is not None:
                try:
                    upstream_sock.close()
                except OSError:
                    pass

    def _handle_http(
        self,
        client: socket.socket,
        method: str,
        target: str,
        version: str,
        headers: list[tuple[str, str]],
        prebuffer: bytes = b"",
    ) -> None:
        if target.startswith("http://") or target.startswith("https://"):
            parsed = urlsplit(target)
            scheme = (parsed.scheme or "http").lower()
            if scheme != "http":
                self._send_error(client, 400, "Bad Request")
                return
            if not parsed.hostname:
                self._send_error(client, 400, "Bad Request")
                return
            host = parsed.hostname
            try:
                port = parsed.port or 80
            except ValueError:
                self._send_error(client, 400, "Bad Request")
                return
            host_header = _bracket_host(host) + (f":{port}" if port != 80 else "")
            url = urlunsplit(
                ("http", host_header, parsed.path or "/", parsed.query, "")
            )
            request_path = parsed.path or "/"
            if parsed.query:
                request_path += "?" + parsed.query
        else:
            raw_host = next(
                (value for name, value in headers if name.lower() == "host"), ""
            )
            if not raw_host:
                self._send_error(client, 400, "Bad Request")
                return
            try:
                host, port = _parse_host_port(raw_host, 80)
            except (GuardProxyError, ValueError):
                self._send_error(client, 400, "Bad Request")
                return
            host_header = _bracket_host(host) + (f":{port}" if port != 80 else "")
            url = f"http://{host_header}{target}"
            request_path = target
        # Doğrula + sabit IP'ye bağlan. Çözüm sonucu tek kez kullanılır.
        addresses = self._resolve(host)
        upstream = self.upstream
        use_upstream_http = bool(upstream and upstream["scheme"] == "http")
        sock = self._connect_pinned(host, port, addresses=addresses)
        try:
            if use_upstream_http:
                request_target = urlunsplit(
                    (
                        "http",
                        host_header,
                        request_path.split("?", 1)[0],
                        request_path.split("?", 1)[1] if "?" in request_path else "",
                        "",
                    )
                )
            else:
                request_target = request_path
            rewritten = self._rewrite_headers(
                headers,
                url=url,
                absolute_request_target=use_upstream_http,
                add_proxy_auth=use_upstream_http,
            )
            # Host başlığı daima hedefin kendi adresi olmalı; istemcinin
            # gönderdiği farklı bir Host başlığına güvenilmez.
            rewritten = [
                (name, value)
                for name, value in rewritten
                if name.lower() != "host"
            ]
            rewritten.insert(0, ("Host", host_header))
            lines = [f"{method} {request_target} {version}"]
            lines.extend(f"{name}: {value}" for name, value in rewritten)
            payload = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
            sock.sendall(payload)
            if prebuffer:
                sock.sendall(prebuffer)
            _relay_until_upstream_closes(client, sock)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _handle_connect(
        self,
        client: socket.socket,
        target: str,
        prebuffer: bytes = b"",
    ) -> None:
        try:
            host, port = _parse_host_port(target, 443)
        except (GuardProxyError, ValueError):
            self._send_error(client, 400, "Bad Request")
            return
        # Hedefi doğrula; erken engellemede tünel açma. Çözüm sonucu tüm
        # bağlantı denemesi boyunca sabitlenir (ikinci DNS sorgusu yok).
        addresses = self._resolve(host)
        if not self.enable_mitm:
            upstream, early_bytes = self._upstream_connect(
                host, port, addresses=addresses
            )
            try:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if early_bytes:
                    client.sendall(early_bytes)
                _relay_tunnel(client, upstream, prebuffer=prebuffer)
            finally:
                try:
                    upstream.close()
                except OSError:
                    pass
            return
        # MITM: istemciye 200 dön, TLS sunucusu olarak sonlandır, iç HTTP
        # isteklerini başlık enjeksiyonuyla hedefe ilet.
        try:
            pem_path, key_path = self._leaf_certificate(host)
        except Exception:
            self._send_error(client, 502, "Bad Gateway")
            return
        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem_path, key_path)
        try:
            tls_client = context.wrap_socket(client, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            tls_client.settimeout(_IO_TIMEOUT)
            request = self._read_request(tls_client)
            if request is None:
                return
            method, request_target, version, headers, body_prebuffer = request
            if not request_target.startswith("/"):
                self._send_error(tls_client, 400, "Bad Request")
                return
            host_header = next(
                (value for name, value in headers if name.lower() == "host"), ""
            )
            display_port = f":{port}" if port != 443 else ""
            url = f"https://{_bracket_host(host)}{display_port}{request_target}"
            upstream, early_bytes = self._upstream_connect(
                host, port, addresses=addresses
            )
            try:
                if early_bytes:
                    # TLS el sıkışması başlamadan hedef veri gönderemez; bu
                    # durum beklenmeyen/bozuk bir upstream tünelidir.
                    self._send_error(tls_client, 502, "Bad Gateway")
                    return
                upstream_context = ssl.create_default_context()
                if not self.ssl_verify:
                    upstream_context.check_hostname = False
                    upstream_context.verify_mode = ssl.CERT_NONE
                try:
                    tls_upstream = upstream_context.wrap_socket(
                        upstream,
                        server_hostname=host if not _looks_like_ip(host) else host,
                    )
                except (ssl.SSLError, OSError):
                    self._send_error(tls_client, 502, "Bad Gateway")
                    return
                try:
                    rewritten = self._rewrite_headers(headers, url=url)
                    rewritten = [
                        (name, value)
                        for name, value in rewritten
                        if name.lower() != "host"
                    ]
                    canonical_host = _bracket_host(host) + (
                        f":{port}" if port != 443 else ""
                    )
                    rewritten.insert(0, ("Host", canonical_host))
                    lines = [f"{method} {request_target} {version}"]
                    lines.extend(f"{name}: {value}" for name, value in rewritten)
                    tls_upstream.sendall(
                        ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
                    )
                    if body_prebuffer:
                        tls_upstream.sendall(body_prebuffer)
                    _relay_tls_response(tls_upstream, tls_client)
                finally:
                    try:
                        tls_upstream.close()
                    except OSError:
                        pass
            finally:
                try:
                    upstream.close()
                except OSError:
                    pass
        finally:
            try:
                tls_client.close()
            except OSError:
                pass


def _looks_like_ip(value: str) -> bool:
    try:
        import ipaddress

        ipaddress.ip_address(str(value).strip("[]"))
        return True
    except ValueError:
        return False


def _bracket_host(host: str) -> str:
    text = str(host or "").strip()
    if ":" in text and not text.startswith("["):
        return f"[{text}]"
    return text


def _relay_tunnel(
    client: socket.socket,
    upstream: socket.socket,
    *,
    prebuffer: bytes = b"",
) -> None:
    """İki soket arasında çift yönlü ham aktarım (CONNECT tüneli)."""
    if prebuffer:
        try:
            upstream.sendall(prebuffer)
        except OSError:
            return
    sockets = [client, upstream]
    try:
        while True:
            readable, _, _ = select.select(sockets, [], [], _IO_TIMEOUT)
            if not readable:
                continue
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                other = upstream if sock is client else client
                try:
                    other.sendall(data)
                except OSError:
                    return
    except (OSError, ValueError):
        return


def _relay_tls_response(upstream: ssl.SSLSocket, client: ssl.SSLSocket) -> None:
    """MITM sonrası upstream HTTP yanıtını istemci TLS soketine aktarır.

    TLS soketleri bloklamayan kipte güvenilir biçimde kullanılamadığından
    (SSLWantRead/Write), yanıt akışı bloklamalı okuma ile aktarılır. İstek
    başlıklarında ``Connection: close`` gönderildiği için upstream yanıt
    sonunda bağlantıyı kapatır.
    """
    while True:
        try:
            data = upstream.recv(65536)
        except (OSError, ssl.SSLError):
            return
        if not data:
            return
        try:
            client.sendall(data)
        except (OSError, ssl.SSLError):
            return


def _relay_until_upstream_closes(
    client: socket.socket,
    upstream: socket.socket,
) -> None:
    """HTTP istek/yanıt aktarımı; upstream (Connection: close) kapanınca biter."""
    client.setblocking(False)
    upstream.setblocking(False)
    try:
        client_open = True
        upstream_open = True
        while upstream_open:
            watch = [upstream]
            if client_open:
                watch.append(client)
            try:
                readable, _, _ = select.select(watch, [], [], _IO_TIMEOUT)
            except (OSError, ValueError):
                break
            if not readable:
                break
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    data = b""
                if sock is upstream:
                    if not data:
                        upstream_open = False
                        break
                    try:
                        client.sendall(data)
                    except OSError:
                        return
                else:
                    if not data:
                        client_open = False
                        try:
                            upstream.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        continue
                    try:
                        upstream.sendall(data)
                    except OSError:
                        return
    finally:
        try:
            client.setblocking(True)
        except OSError:
            pass
        try:
            upstream.setblocking(True)
        except OSError:
            pass


class _ThreadingServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    guard: GuardProxy


@contextlib.contextmanager
def running_guard_proxy(
    *,
    allow_private: bool = False,
    upstream_proxy: str = "",
    header_provider: HeaderProvider | None = None,
    ssl_verify: bool = True,
    enable_mitm: bool = False,
) -> Iterator[GuardProxy]:
    proxy = GuardProxy(
        allow_private=allow_private,
        upstream_proxy=upstream_proxy,
        header_provider=header_provider,
        ssl_verify=ssl_verify,
        enable_mitm=enable_mitm,
    )
    proxy.start()
    try:
        yield proxy
    finally:
        proxy.close()
