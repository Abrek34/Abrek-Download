"""Tarayıcı eklentisi ile uygulama arasındaki yerel HTTP köprüsü."""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlparse

from .config import API_HOST, API_PORT, is_valid_api_token, normalize_api_token
from .i18n import current_language, t
from .manager import DownloadManager
from .utils import is_junk_capture_url

log = logging.getLogger("videoavci.api")

MAX_BODY = 1024 * 1024
_CHROME_EXTENSION_RE = re.compile(r"chrome-extension://[a-p]{32}")
_MOZ_EXTENSION_RE = re.compile(
    r"moz-extension://[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_SAFARI_EXTENSION_RE = re.compile(
    r"safari(?:-web)?-extension://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)
ALLOWED_HOSTS = {
    API_HOST,
    "localhost",
    f"{API_HOST}:{API_PORT}",
    f"localhost:{API_PORT}",
}
ALLOWED_LOCAL_ORIGINS = {
    f"http://{API_HOST}:{API_PORT}",
    f"http://localhost:{API_PORT}",
}


def host_allowed(value: str | None) -> bool:
    """Yalnızca yerel köprü adresine yapılan istekleri kabul et.

    Host başlığını doğrulamak, DNS yeniden bağlama (rebinding) saldırılarına
    karşı ek bir koruma katmanı sağlar.
    """
    if not value:
        return False
    return value.strip().lower() in ALLOWED_HOSTS


def origin_allowed(origin: str | None, host: str | None = None) -> bool:
    """Yalnızca tarayıcı eklentisi ve yerel panodan gelen istekleri kabul et.

    ``Origin`` başlığı yoksa veya ``null`` ise istek reddedilir; böylece
    harici siteler/curl gibi kaynaklar köprüyü kullanamaz. ``Origin`` yoksa
    ancak ``Host`` localhost/127.0.0.1 ise aynı-origin olduğu kabul edilir.
    Eklenti origin biçimleri tarayıcıların ürettiği kesin biçimlerle
    sınırlandırılır; rastgele ``chrome-extension://...`` değerleri kabul
    edilmez.
    """
    if not origin:
        # Origin başlığı yoksa yalnızca yerel (localhost) sunucudan gelen
        # aynı-origin isteğe izin ver.
        if host and host_allowed(host):
            return True
        return False
    origin = origin.strip()
    if not origin or origin == "null":
        return False
    lowered = origin.lower()
    if lowered in ALLOWED_LOCAL_ORIGINS:
        return True
    if _CHROME_EXTENSION_RE.fullmatch(origin):
        return True
    if _MOZ_EXTENSION_RE.fullmatch(lowered):
        return True
    if _SAFARI_EXTENSION_RE.fullmatch(lowered):
        return True
    return False


class ApiRateLimiter:
    """İstemci başına token kovası tabanlı istek hızı sınırlayıcı.

    Yerel köprüye kasıtlı ya da kazara gelen istek fırtınalarının CPU ve
    arayüzü kilitlemesini engeller. Eklentinin toplu yakalama gönderimleri
    için cömert bir kapasiteyle başlar.
    """

    def __init__(self, capacity: float = 300.0, refill_per_second: float = 100.0):
        self.capacity = max(1.0, float(capacity))
        self.refill = max(0.1, float(refill_per_second))
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str, cost: float = 1.0, now_value: float | None = None) -> bool:
        current = time.monotonic() if now_value is None else float(now_value)
        bucket_key = str(key or "local")
        with self._lock:
            tokens, last = self._buckets.get(bucket_key, (self.capacity, current))
            tokens = min(self.capacity, tokens + max(0.0, current - last) * self.refill)
            if tokens < cost:
                self._buckets[bucket_key] = (tokens, current)
                return False
            self._buckets[bucket_key] = (tokens - cost, current)
            # Sözlüğün sınırsız büyümesini engelle (çok sayıda farklı istemci).
            if len(self._buckets) > 256:
                cutoff = current - 120.0
                self._buckets = {
                    item_key: value
                    for item_key, value in self._buckets.items()
                    if value[1] >= cutoff or item_key == bucket_key
                }
            return True


class ApiHttpServer(ThreadingHTTPServer):
    # Soket seçenekleri sunucu kurulmadan önce sınıf düzeyinde tanımlanmalı;
    # aksi halde yeniden başlatmalarda "address already in use" görülebilir.
    allow_reuse_address = True
    daemon_threads = True


class ApiHandler(BaseHTTPRequestHandler):
    manager: DownloadManager
    rate_limiter: ApiRateLimiter | None = None
    server_version = "VideoAvciAPI/1.0"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------------ helpers
    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _origin(self) -> str | None:
        return self.headers.get("Origin")

    def _origin_allowed(self, origin: str | None, host: str | None = None) -> bool:
        return origin_allowed(origin, host)

    def _configured_token(self) -> str:
        config = getattr(self.manager, "config", None)
        if config is None:
            return ""
        try:
            if hasattr(config, "get"):
                value = config.get("api_token", "")
            else:
                value = getattr(config, "api_token", "")
        except Exception:
            return ""
        return normalize_api_token(value) if is_valid_api_token(value) else ""

    def _token_allowed(self) -> bool:
        """``X-Abrek-Token`` başlığını fail-closed olarak doğrular.

        Geçerli yapılandırılmış token yoksa (boş, kısa veya bozuk) erişim
        reddedilir. Karşılaştırma sabit zamanlıdır.
        """
        token = self._configured_token()
        if not token:
            return False
        provided = str(self.headers.get("X-Abrek-Token", "") or "").strip()
        if not is_valid_api_token(provided):
            return False
        # Zamanlama saldırılarını engellemek için sabit zamanlı karşılaştırma.
        try:
            return hmac.compare_digest(provided.encode("utf-8"), token.encode("utf-8"))
        except (TypeError, UnicodeError):
            return False

    def _check_token(self) -> bool:
        if self._token_allowed():
            return True
        self._send_json(403, {"ok": False, "error": t("server.error.token")})
        return False

    def _check_rate_limit(self) -> bool:
        limiter = getattr(self, "rate_limiter", None)
        if limiter is None:
            return True
        try:
            client = str(self.client_address[0])
        except Exception:
            client = "local"
        if limiter.allow(client):
            return True
        self._send_json(
            429,
            {"ok": False, "error": t("server.error.rate_limit")},
        )
        return False

    def _cors_headers(self) -> dict[str, str]:
        origin = self._origin()
        headers = {
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Abrek-Token",
            "Access-Control-Max-Age": "86400",
            "Vary": "Origin",
        }
        origin_ok = bool(origin and origin_allowed(origin))
        if (
            origin_ok
            and self.headers.get("Access-Control-Request-Private-Network") == "true"
        ):
            # Chrome'un genel sitelerden yerel ağa erişim ön kontrolü yalnızca
            # izin verilen eklenti/yerel origin'e bildirilir.
            headers["Access-Control-Allow-Private-Network"] = "true"
        if origin_ok:
            headers["Access-Control-Allow-Origin"] = origin
        return headers

    @staticmethod
    def _security_headers() -> dict[str, str]:
        return {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        }

    def _send_json(self, status: int, data: Any) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400:
            # Hata yanıtlarında istek gövdesi okunmamış olabilir; HTTP/1.1
            # bağlantısını kapatarak artık baytların sonraki istek sanılmasını
            # engelle.
            self.close_connection = True
            self.send_header("Connection", "close")
        for key, value in self._security_headers().items():
            self.send_header(key, value)
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_html(self, status: int, html: str) -> None:
        payload = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, value in self._security_headers().items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _check_origin(self) -> bool:
        origin = self._origin()
        host = self.headers.get("Host")
        if self._origin_allowed(origin, host):
            return True
        self._send_json(403, {"ok": False, "error": t("server.error.origin")})
        return False

    def _check_host(self) -> bool:
        if host_allowed(self.headers.get("Host")):
            return True
        self._send_json(403, {"ok": False, "error": t("server.error.host")})
        return False

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError, OverflowError):
            length = 0
        if length < 0:
            self._send_json(400, {"ok": False, "error": t("server.error.body")})
            return None
        if length == 0:
            return {}
        if length > MAX_BODY:
            self._send_json(413, {"ok": False, "error": t("server.error.too_large")})
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"ok": False, "error": t("server.error.json")})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {"ok": False, "error": t("server.error.json_object")})
            return None
        return data

    # -------------------------------------------------------------------- routes
    def do_OPTIONS(self) -> None:
        if not self._check_host() or not self._check_origin() or not self._check_rate_limit():
            return
        self.send_response(204)
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if not self._check_host() or not self._check_origin() or not self._check_rate_limit():
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/api/health" or path == "/api/ping":
            self._send_json(200, self._public_health())
            return
        if (
            path in {"/api/captures", "/api/tasks", "/api/stats"}
            or path.startswith("/api/tasks/")
        ) and not self._check_token():
            return
        if path == "/api/captures":
            snapshot = self.manager.snapshot()
            self._send_json(200, {"ok": True, "captures": snapshot["captures"]})
            return
        if path == "/api/tasks":
            snapshot = self.manager.snapshot()
            self._send_json(200, {"ok": True, "tasks": snapshot["tasks"], **{k: v for k, v in snapshot.items() if k not in {"tasks", "captures"}}})
            return
        if path == "/api/stats":
            self._send_json(200, {"ok": True, **self.manager.stats()})
            return
        if path.startswith("/api/tasks/"):
            parts = path.strip("/").split("/")
            if len(parts) == 3:
                task = self.manager.get_task(unquote(parts[2]))
                if task is None:
                    self._send_json(404, {"ok": False, "error": t("server.error.task_not_found")})
                    return
                self._send_json(200, {"ok": True, "task": task.snapshot()})
                return
        if path == "/":
            self._send_html(200, self._dashboard_html())
            return
        self._send_json(404, {"ok": False, "error": t("server.error.not_found")})

    def _public_health(self) -> dict[str, Any]:
        """Eklenti eşleştirmesi için asgari sağlık yanıtını döndürür.

        Sürüm dışındaki yt-dlp sürümü, indirme klasörü yolu, istatistikler
        gibi yerel bilgiler bu uç noktadan sızdırılmaz.
        """
        raw = self.manager.health()
        raw = raw if isinstance(raw, dict) else {}
        return {
            "ok": bool(raw.get("ok", True)),
            "app": str(raw.get("app") or "Abrek Download"),
            "version": str(raw.get("version") or ""),
            "token_required": True,
            "token_ok": self._token_allowed(),
        }

    def do_POST(self) -> None:
        if not self._check_host() or not self._check_origin() or not self._check_rate_limit():
            return
        if not self._check_token():
            return
        path = urlparse(self.path).path.rstrip("/")
        payload = self._read_json()
        if payload is None:
            return

        if path == "/api/captures":
            if is_junk_capture_url(str(payload.get("url") or "")):
                # Reklam/analitik istekleri (Cloudflare rum, Google log vb.)
                # video değildir; eski eklentilerden gelse bile listeye ekleme.
                self._send_json(
                    200, {"ok": True, "ignored": True, "duplicate": True}
                )
                return
            if self.manager.config.get("capture_paused"):
                self._send_json(200, {"ok": True, "paused": True, "duplicate": True})
                return
            try:
                capture, duplicate = self.manager.add_capture(payload)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                log.exception("Yakalama eklenemedi")
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "duplicate": duplicate,
                    "capture": capture.to_dict(),
                },
            )
            return

        if path == "/api/download":
            url = str(payload.get("url") or "").strip()
            kind = str(payload.get("kind") or "auto")
            if kind != "page" and is_junk_capture_url(url):
                # Eski eklentilerden gelen altyazı/embed gibi video olmayan
                # bağlantılar kuyruğa hatalı görev eklemesin.
                self._send_json(
                    200, {"ok": True, "ignored": True, "duplicate": True}
                )
                return
            try:
                task, duplicate = self.manager.add_url(
                    url,
                    quality=payload.get("quality"),
                    kind=kind,
                    title=str(payload.get("title") or ""),
                    page_url=str(payload.get("page_url") or payload.get("pageUrl") or ""),
                    referer=str(payload.get("referer") or ""),
                    priority=str(payload.get("priority") or "normal"),
                )
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                log.exception("İndirme eklenemedi")
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            self._send_json(200, {"ok": True, "duplicate": duplicate, "task": task.snapshot()})
            return

        if path.startswith("/api/captures/") and path.endswith("/download"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                capture_id = unquote(parts[2])
                try:
                    task, duplicate = self.manager.download_capture(capture_id)
                except ValueError as exc:
                    self._send_json(404, {"ok": False, "error": str(exc)})
                    return
                except Exception as exc:
                    log.exception("Yakalanan video indirilemedi")
                    self._send_json(500, {"ok": False, "error": str(exc)})
                    return
                self._send_json(
                    200,
                    {"ok": True, "duplicate": duplicate, "task": task.snapshot()},
                )
                return

        if path.startswith("/api/tasks/"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                _, _, raw_task_id, action = parts
                task_id = unquote(raw_task_id)
                if action == "priority":
                    task = self.manager.get_task(task_id)
                    if task is None:
                        self._send_json(404, {"ok": False, "error": t("server.error.task_not_found")})
                        return
                    setter = getattr(self.manager, "set_priority", None)
                    priority = str(payload.get("priority") or "")
                    if not callable(setter) or not setter(task_id, priority):
                        self._send_json(400, {"ok": False, "error": t("server.error.priority")})
                        return
                    task = self.manager.get_task(task_id)
                    self._send_json(200, {"ok": True, "task": task.snapshot() if task else None})
                    return
                actions = {
                    "pause": "pause_task",
                    "resume": "resume_task",
                    "cancel": "cancel_task",
                    "retry": "retry_task",
                }
                method_name = actions.get(action)
                handler = (
                    getattr(self.manager, method_name, None) if method_name else None
                )
                if handler is not None:
                    task = self.manager.get_task(task_id)
                    if task is None:
                        self._send_json(404, {"ok": False, "error": t("server.error.task_not_found")})
                        return
                    handler(task_id)
                    task = self.manager.get_task(task_id)
                    self._send_json(200, {"ok": True, "task": task.snapshot() if task else None})
                    return

        self._send_json(404, {"ok": False, "error": t("server.error.not_found")})

    def do_DELETE(self) -> None:
        if not self._check_host() or not self._check_origin() or not self._check_rate_limit():
            return
        if not self._check_token():
            return
        path = urlparse(self.path).path.rstrip("/")
        if path == "/api/captures":
            self.manager.clear_captures()
            self._send_json(200, {"ok": True})
            return
        if path.startswith("/api/captures/"):
            capture_id = unquote(path.split("/")[-1])
            self.manager.remove_capture(capture_id)
            self._send_json(200, {"ok": True})
            return
        if path.startswith("/api/tasks/"):
            task_id = unquote(path.split("/")[-1])
            removed = self.manager.remove_task(task_id)
            self._send_json(200, {"ok": removed})
            return
        self._send_json(404, {"ok": False, "error": t("server.error.not_found")})

    # ------------------------------------------------------------------ dashboard
    def _dashboard_html(self) -> str:
        health = self.manager.health()
        version = escape(str(health.get("version") or ""))
        ytdlp = escape(str(health.get("ytdlp") or ""))
        active = escape(str(health.get("active") or 0))
        captures = escape(str(health.get("captures") or 0))
        download_dir = escape(str(health.get("download_dir") or ""))
        lang = escape(current_language())
        title = escape(t("server.title"))
        heading = escape(t("server.heading"))
        running = escape(t("server.dashboard.running"))
        desc = escape(t("server.dashboard.desc")).replace("\n", "<br>")
        version_label = escape(t("server.dashboard.version"))
        active_label = escape(t("server.dashboard.active"))
        captures_label = escape(t("server.dashboard.captures"))
        folder_label = escape(t("server.dashboard.download_dir"))
        api_label = escape(t("server.dashboard.api"))
        api_url = f"http://{escape(API_HOST)}:{escape(str(API_PORT))}/api/health"
        return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{margin:0;background:#0f1117;color:#e8ecf5;font:15px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh}}
.card{{background:#171b24;border:1px solid #2a3040;border-radius:18px;padding:34px 38px;max-width:560px;box-shadow:0 20px 60px #0007}}
h1{{margin:0 0 6px;font-size:26px}} .ok{{color:#52d68a}} .muted{{color:#8b93a7;line-height:1.6}}
code{{background:#0f1117;border:1px solid #2a3040;border-radius:7px;padding:3px 7px;color:#8fb4ff}}
.row{{display:flex;justify-content:space-between;border-top:1px solid #242a37;padding:9px 0}}
</style></head><body><div class="card">
<h1>{heading}</h1>
<p class="ok">{running}</p>
<p class="muted">{desc}</p>
<div class="row"><span>{version_label}</span><b>{version}</b></div>
<div class="row"><span>yt-dlp</span><b>{ytdlp}</b></div>
<div class="row"><span>{active_label}</span><b>{active}</b></div>
<div class="row"><span>{captures_label}</span><b>{captures}</b></div>
<div class="row"><span>{folder_label}</span><b style="max-width:320px;overflow:hidden;text-overflow:ellipsis">{download_dir}</b></div>
<p class="muted">{api_label}: <code>{escape(api_url)}</code></p>
</div></body></html>"""


class ApiServer:
    def __init__(self, manager: DownloadManager, host: str = API_HOST, port: int = API_PORT):
        self.manager = manager
        self.host = host
        self.port = port
        self.rate_limiter = ApiRateLimiter()
        handler = type(
            "BoundApiHandler",
            (ApiHandler,),
            {"manager": manager, "rate_limiter": self.rate_limiter},
        )
        self.httpd = ApiHttpServer((host, port), handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            kwargs={"poll_interval": 0.3},
            name="videoavci-api",
            daemon=True,
        )

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        self.thread.start()
        log.info("Yerel API başladı: %s", self.url)

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        log.info("Yerel API durdu")
