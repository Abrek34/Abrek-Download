"""Çok parçalı, duraklatılabilir doğrudan dosya indirici."""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

import requests
from urllib3 import exceptions as urllib3_exceptions

from .config import PARTS_DIR
from .errors import (
    AuthenticationError,
    DiskSpaceError,
    DownloadError,
    NotDirectError,
    PermanentDownloadError,
    ResourceNotFoundError,
    TransientDownloadError,
    error_from_http,
    error_from_os,
    error_from_request,
    error_from_urllib3,
)
from .i18n import t
from .netguard import BlockedUrlError, open_safe, validate_url
from .utils import (
    USER_AGENT,
    cookies_file_path,
    filename_from_url,
    free_space,
    human_size,
    is_transient_error,
    load_json,
    new_http_session,
    parse_retry_after,
    redact_url,
    requests_proxies,
    sanitize_filename,
    unique_path,
)

ProgressCallback = Callable[[int, int, float, float, int], None]
StatusCallback = Callable[[str, str], None]
TitleCallback = Callable[[str, str, int], None]
LogCallback = Callable[[str], None]

# Sunucu tarafındaki geçici hatalar; otomatik geri çekilme ile yeniden denenir.
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}
MAX_PART_RETRIES = 4
SPACE_MARGIN = 64 * 1024 * 1024


class DownloadPaused(Exception):
    pass


class DownloadCanceled(Exception):
    pass


def plan_segments(total: int, count: int) -> list[dict]:
    """Dosya boyutunu istenen sayıda bitişik bayt aralığına böler."""
    total = max(0, int(total or 0))
    count = max(1, int(count or 1))
    if total <= 0:
        return [{"start": 0, "end": -1}]
    # Dosyadan fazla parça istemek boş aralıklar üretir; sayıyı sınırla.
    count = min(count, total)
    segments = []
    for index in range(count):
        start = total * index // count
        end = total * (index + 1) // count - 1
        segments.append({"start": start, "end": end})
    return segments


def _response_headers(response) -> dict:
    """Yanıt başlıklarını güvenle döner; eksik alanlarda boş sözlük verir."""
    headers = getattr(response, "headers", None)
    return headers if callable(getattr(headers, "get", None)) else {}


def _response_status(response) -> int:
    try:
        return int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _response_url(response, fallback: str) -> str:
    return str(getattr(response, "url", "") or fallback)


def _parse_content_range(value: str) -> tuple[int, int, int | None] | None:
    match = re.fullmatch(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*", str(value or ""), re.I)
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    total = None if match.group(3) == "*" else int(match.group(3))
    if end < start or (total is not None and end >= total):
        return None
    return start, end, total


class RateLimiter:
    def __init__(self, kbps: int):
        self.rate = max(0, int(kbps)) * 1024
        self.lock = threading.Lock()
        self.next_time = time.monotonic()

    def consume(self, amount: int, should_stop: Callable[[], bool]) -> None:
        if not self.rate or amount <= 0:
            return
        with self.lock:
            now = time.monotonic()
            self.next_time = max(self.next_time, now) + amount / self.rate
            wait = self.next_time - now
        end = time.monotonic() + wait
        while True:
            if should_stop():
                return
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))


class SharedRateLimiter:
    """Birden çok indirme arasında toplam hız limitini adil paylaştırır.

    Her indirme aynı limiti ayrı ayrı uygularsa toplam bant genişliği
    ``limit × eşzamanlı indirme`` olur. Bu sınıf aktif indirme sayısına göre
    limiti böler; böylece bir görev diğerlerinin bant genişliğini tüketmez.
    """

    def __init__(self, total_kbps: int = 0):
        self._lock = threading.Lock()
        self.total_kbps = max(0, int(total_kbps or 0))
        self.active = 0
        self.next_time = time.monotonic()

    def attach(self, total_kbps: int | None = None) -> None:
        with self._lock:
            if total_kbps is not None:
                self.total_kbps = max(0, int(total_kbps or 0))
            self.active += 1
            self.next_time = max(self.next_time, time.monotonic())

    def detach(self) -> None:
        with self._lock:
            self.active = max(0, self.active - 1)

    def consume(self, amount: int, should_stop: Callable[[], bool]) -> None:
        if amount <= 0:
            return
        with self._lock:
            limit = self.total_kbps
            if not limit:
                return
            rate = (limit * 1024.0) / max(1, self.active)
            now = time.monotonic()
            self.next_time = max(self.next_time, now) + amount / rate
            wait = self.next_time - now
        end = time.monotonic() + wait
        while True:
            if should_stop():
                return
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))


def adaptive_connection_count(
    total: int,
    configured: int,
    *,
    latency_s: float = 0.0,
    speed_bps: float = 0.0,
) -> int:
    """Dosya boyutu, sunucu gecikmesi ve gözlenen hıza göre bağlantı sayısı.

    - Küçük dosyalarda (< 1 MiB) gereksiz parçalama yapılmaz.
    - Her ek bağlantı için yaklaşık 1 MiB dosya gerekir; kullanıcı üst sınırı
      ve 16 bağlantı güvenlik tavanı aşılmaz.
    - Yüksek gecikmeli (>= 0.5 sn) bağlantılarda tek akış yavaş kalacağından
      boyut yeterliyse üst sınıra kadar paralellik artırılır.
    - Düşük gecikmede ölçülen hız çok düşükse (sunucu kısıtlıyor olabilir)
      bağlantı sayısı yarıya indirilir.
    """
    total = max(0, int(total or 0))
    configured = max(1, min(16, int(configured or 1)))
    if total < 1024 * 1024:
        return 1
    by_size = max(1, total // (1024 * 1024))
    count = max(1, min(configured, by_size, 16))
    try:
        latency = max(0.0, float(latency_s or 0.0))
        speed = max(0.0, float(speed_bps or 0.0))
    except (TypeError, ValueError):
        latency, speed = 0.0, 0.0
    if latency >= 0.5 and total >= 4 * 1024 * 1024:
        count = min(configured, max(count, min(configured, count * 2)))
    elif speed > 0 and speed < 256 * 1024 and latency < 0.2 and count > 1:
        count = max(1, count // 2)
    return max(1, min(16, count))


def retry_wait_seconds(
    attempt: int,
    *,
    retry_after: float = 0.0,
    cap: float = 60.0,
    rng: Callable[[float, float], float] | None = None,
) -> float:
    """Üstel geri çekilme + jitter; sunucunun Retry-After değerine saygılı."""
    uniform = rng or random.uniform
    exponent = min(6, max(0, int(attempt or 0)))
    base = min(float(cap), float(2 ** exponent))
    jittered = base * uniform(0.85, 1.15)
    try:
        server_wait = max(0.0, float(retry_after or 0.0))
    except (TypeError, ValueError):
        server_wait = 0.0
    return min(float(cap), max(server_wait, jittered))


class DirectDownloader:
    """Sunucunun desteklediği ölçüde Range istekleriyle parçalı indirir."""

    def __init__(
        self,
        task,
        config,
        progress_cb: ProgressCallback,
        status_cb: StatusCallback,
        title_cb: TitleCallback,
        log_cb: LogCallback | None = None,
        shared_limiter: SharedRateLimiter | None = None,
    ):
        self.task = task
        self.config = config
        self.progress_cb = progress_cb
        self.status_cb = status_cb
        self.title_cb = title_cb
        self.log_cb = log_cb or (lambda _line: None)

        self.session = self._new_session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.range_failed = threading.Event()
        self.shared_limiter = shared_limiter
        self._limiter_attached = False
        self._throttle_lock = threading.Lock()
        self._throttle_until = 0.0
        self.probe_latency = 0.0

        self.part_dir = PARTS_DIR / task.id
        self.meta_path = self.part_dir / "meta.json"
        self.meta: dict = {}

        self.final_url = task.url
        self.total = 0
        self.ranges_supported = False
        self.filename = ""
        self.etag = ""
        self.last_modified = ""
        self.content_md5 = ""
        self.segments: list[dict] = []

        self._lock = threading.Lock()
        self._downloaded = 0
        self._speed = 0.0
        self._speed_bytes = 0
        self._speed_time = time.monotonic()
        self._last_emit = 0.0
        self._error: DownloadError | None = None
        self._error_lock = threading.Lock()
        self.limiter = RateLimiter(int(config.get("speed_limit_kbps", 0) or 0))

    def _new_session(self) -> requests.Session:
        """Yapılandırılmış proxy, SSL ve sıkı çerezlerle yeni HTTP oturumu döner."""
        try:
            verify = bool(self.config.get("ssl_verify", True))
        except Exception:
            verify = True
        proxies = requests_proxies(self.config.get("proxy", ""))
        cookie_path = cookies_file_path(self.config.get("cookies_file", ""))
        session = new_http_session(
            verify=verify,
            proxies=proxies,
            cookie_path=cookie_path,
            user_agent=USER_AGENT,
        )
        session.headers.update({"User-Agent": USER_AGENT})
        return session

    # -------------------------------------------------------- güvenlik / limit
    def _allow_private(self) -> bool:
        try:
            return bool(self.config.get("allow_local_network", False))
        except Exception:
            return False

    def _validate_target(self, url: str) -> None:
        """SSRF denetimi: engellenen hedefte kalıcı hata yükseltir."""
        try:
            validate_url(url, allow_private=self._allow_private(), resolve=True)
        except BlockedUrlError as exc:
            raise PermanentDownloadError(str(exc), code="blocked_url") from exc

    def _open_safe(self, session: requests.Session, method: str, url: str, **kwargs):
        """Güvenli istek aç; engellenen hedefi kalıcı indirme hatasına çevir."""
        try:
            return open_safe(
                session,
                method,
                url,
                allow_private=self._allow_private(),
                **kwargs,
            )
        except BlockedUrlError as exc:
            raise PermanentDownloadError(str(exc), code="blocked_url") from exc

    def _consume(self, amount: int) -> None:
        if self.shared_limiter is not None:
            self.shared_limiter.consume(amount, self.should_stop)
            return
        self.limiter.consume(amount, self.should_stop)

    def _attach_limiter(self) -> None:
        if self.shared_limiter is not None and not self._limiter_attached:
            try:
                kbps = int(self.config.get("speed_limit_kbps", 0) or 0)
            except (TypeError, ValueError):
                kbps = 0
            self.shared_limiter.attach(kbps)
            self._limiter_attached = True

    def _detach_limiter(self) -> None:
        if self.shared_limiter is not None and self._limiter_attached:
            self.shared_limiter.detach()
            self._limiter_attached = False

    def _note_throttle(self, retry_after: float) -> None:
        """429/503 yanıtında tüm parçacıkları kısa süre yavaşlatır."""
        try:
            delay = max(1.0, min(120.0, float(retry_after or 1.0)))
        except (TypeError, ValueError):
            delay = 1.0
        with self._throttle_lock:
            self._throttle_until = max(self._throttle_until, time.monotonic() + delay)

    def _wait_for_throttle(self) -> None:
        while not self.should_stop():
            with self._throttle_lock:
                remaining = self._throttle_until - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.25, remaining))

    # ------------------------------------------------------------------ events
    def pause(self) -> None:
        self.pause_event.set()

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.set()

    def should_stop(self) -> bool:
        return self.pause_event.is_set() or self.cancel_event.is_set()

    def _check_stop(self) -> None:
        if self.cancel_event.is_set():
            raise DownloadCanceled()
        if self.pause_event.is_set():
            raise DownloadPaused()

    # ------------------------------------------------------------------- probe
    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "tr,en;q=0.9",
            # Sıkıştırılmış yanıtlar Content-Length ile yazılan bayt sayısını
            # uyumsuzlaştırabilir; Range hesapları için sıkıştırmayı kapat.
            "Accept-Encoding": "identity",
        }
        if self.task.referer:
            headers["Referer"] = self.task.referer
        return headers

    def _request_probe(self, headers: dict[str, str]):
        """HEAD ile hızlıca dener, gerekiyorsa Range destekli GET'e düşer."""
        try:
            head = self._open_safe(
                self.session,
                "head",
                self.task.url,
                headers=headers,
                timeout=(20, 45),
            )
        except requests.RequestException:
            head = None

        if head is not None:
            status = _response_status(head)
            head_headers = _response_headers(head)
            content_type = (head_headers.get("Content-Type") or "").lower()
            content_length = head_headers.get("Content-Length")
            accept_ranges = (head_headers.get("Accept-Ranges") or "").lower()
            try:
                numeric_length = int(content_length or 0)
            except (TypeError, ValueError):
                numeric_length = 0
            # HEAD bazen boş/yanıltıcı olur. Boyut yoksa, HTML dönerse veya
            # Range desteği doğrulanamadıysa küçük bir GET ile kontrol et.
            needs_get = (
                status >= 400
                or not content_length
                or "text/html" in content_type
                or status in (403, 405, 501)
                or (
                    status == 200
                    and "bytes" not in accept_ranges
                    and numeric_length >= 1024 * 1024
                )
            )
            if not needs_get:
                return head
            try:
                head.close()
            except Exception:
                pass

        # Range: bytes=0-0 yanıtı hem gerçek boyutu hem de çok parçalı desteği
        # gösterir; sunucu 200 dönerse tek akışa düşülür.
        return self._open_safe(
            self.session,
            "get",
            self.task.url,
            headers={**headers, "Range": "bytes=0-0"},
            timeout=(20, 45),
            stream=True,
        )

    def _wait_before_retry(self, seconds: float, attempt: int) -> None:
        """Duraklat/iptal sinyallerine saygılı geri çekilme beklemesi."""
        end_time = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end_time:
            if self.should_stop():
                return
            time.sleep(min(0.2, max(0.0, end_time - time.monotonic())))

    @staticmethod
    def _as_download_error(exc: BaseException, prefix: str = "") -> DownloadError:
        """Alt katmandan gelen hatayı tür bilgisini koruyarak sarmalar."""
        if isinstance(exc, DownloadError):
            message = f"{prefix}: {exc}" if prefix else str(exc)
            return DownloadError(
                message,
                kind=exc.kind,
                code=exc.code,
                retry_after=getattr(exc, "retry_after", 0.0),
            )
        if isinstance(exc, requests.RequestException):
            return error_from_request(exc, prefix)
        if isinstance(exc, OSError):
            return error_from_os(exc, prefix)
        if isinstance(exc, (urllib3_exceptions.HTTPError, http.client.HTTPException)):
            return error_from_urllib3(exc, prefix)
        message = f"{prefix}: {exc}" if prefix else str(exc)
        return DownloadError(message)

    @staticmethod
    def _stream_read_error(exc: BaseException) -> DownloadError | None:
        """Akış okumasında çıkan taşıma katmanı hatasını tipli hataya çevirir."""
        if isinstance(exc, DownloadError):
            return exc
        if isinstance(exc, requests.RequestException):
            return error_from_request(exc)
        if isinstance(exc, (urllib3_exceptions.HTTPError, http.client.HTTPException)):
            return error_from_urllib3(exc)
        return None

    @staticmethod
    def _header_int(value) -> int | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return int(text)
        except (TypeError, ValueError):
            return None

    def _validate_partial_headers(
        self,
        response_headers,
        expected_bytes: int,
    ) -> None:
        """206 yanıtının Content-Length/ETag değerlerini istekle karşılaştırır."""
        content_length = self._header_int(response_headers.get("Content-Length"))
        if content_length is not None and content_length != int(expected_bytes):
            raise PermanentDownloadError(
                t("direct.part.range_invalid"),
                code="invalid_content_length",
            )
        response_etag = str(response_headers.get("ETag") or "").strip()
        if self.etag and response_etag and response_etag != self.etag:
            raise TransientDownloadError(
                t("direct.part.incomplete_response"),
                code="content_changed",
            )

    def _validate_full_headers(self, response_headers) -> None:
        """200 yanıtının Content-Length değerini beklenen boyutla karşılaştırır."""
        if not self.total:
            return
        content_length = self._header_int(response_headers.get("Content-Length"))
        if content_length is not None and content_length != self.total:
            raise TransientDownloadError(
                t("direct.part.incomplete_response"),
                code="content_length_mismatch",
            )

    def probe(self) -> None:
        self._check_stop()
        self._validate_target(self.task.url)
        headers = self._headers()
        last_error: DownloadError | None = None
        for attempt in range(3):
            response = None
            try:
                probe_started = time.monotonic()
                response = self._request_probe(headers)
                self.probe_latency = max(0.0, time.monotonic() - probe_started)
                final_url = _response_url(response, self.task.url)
                try:
                    validate_url(
                        final_url,
                        allow_private=self._allow_private(),
                        resolve=True,
                    )
                except BlockedUrlError as exc:
                    raise PermanentDownloadError(str(exc), code="blocked_url") from exc
                response_headers = _response_headers(response)
                status = _response_status(response)
                content_type = (response_headers.get("Content-Type") or "").lower()
                content_length = response_headers.get("Content-Length")
                accept_ranges = (response_headers.get("Accept-Ranges") or "").lower()

                if status in RETRYABLE_STATUS or 500 <= status < 600:
                    retry_after = min(
                        120,
                        parse_retry_after(
                            response_headers.get("Retry-After"),
                            default=min(30, 2 ** attempt),
                        ),
                    )
                    message = (
                        t("direct.probe.http_retryable", status=status)
                        if status in RETRYABLE_STATUS
                        else t("direct.probe.http_status", status=status)
                    )
                    raise error_from_http(status, message, retry_after=retry_after)

                if status in (401, 403):
                    raise AuthenticationError(
                        t("direct.probe.auth", status=status)
                    )
                if status == 404:
                    raise ResourceNotFoundError(t("direct.probe.not_found"))
                if status >= 400 and status != 416:
                    raise error_from_http(
                        status, t("direct.probe.http_status", status=status)
                    )

                content_type_main = content_type.split(";")[0].strip()
                if "text/html" in content_type_main or "application/xhtml" in content_type_main:
                    raise NotDirectError(t("direct.probe.html_page"))

                content_range = response_headers.get("Content-Range") or ""
                range_total = 0
                match = re.search(r"/\s*(\d+)\s*$", content_range)
                if match:
                    range_total = int(match.group(1))
                total = range_total
                if not total and content_length and status != 206:
                    try:
                        total = int(content_length)
                    except ValueError:
                        total = 0
                if status == 206:
                    self.ranges_supported = True
                elif "bytes" in accept_ranges:
                    self.ranges_supported = True
                elif total and total > 0:
                    # HEAD 200 + Accept-Ranges yok; Range desteklemediğini varsay.
                    self.ranges_supported = False

                self.final_url = final_url
                self.total = max(0, total)
                self.etag = str(response_headers.get("ETag") or "").strip()
                self.last_modified = str(response_headers.get("Last-Modified") or "").strip()
                self.content_md5 = re.sub(
                    r"[\r\n]+", "", str(response_headers.get("Content-MD5") or "")
                ).strip()[:512]
                disposition = response_headers.get("Content-Disposition")
                filename = filename_from_url(
                    self.final_url,
                    disposition,
                    content_type_main,
                    fallback_title=self.task.title or "video",
                )
                # "video", "watch", "index" gibi genel adlarda sayfa başlığını kullan.
                generic = {
                    "video", "watch", "play", "index", "master", "manifest",
                    "stream", "media", "download",
                }
                base = os.path.splitext(filename)[0].lower()
                if self.task.title and base in generic:
                    ext = os.path.splitext(filename)[1] or ".mp4"
                    filename = sanitize_filename(self.task.title + ext)
                self.filename = filename
                self.title_cb(self.task.title or os.path.splitext(filename)[0], filename, self.total)
                self.log_cb(
                    f"Probe: {redact_url(self.final_url, 200)} | {self.total} bayt | "
                    f"range={self.ranges_supported} | {self.filename}"
                )
                return
            except NotDirectError:
                raise
            except DownloadError as exc:
                last_error = exc
                if attempt < 2 and is_transient_error(exc):
                    wait = retry_wait_seconds(
                        attempt, retry_after=exc.retry_after, cap=120.0
                    )
                    self._wait_before_retry(wait, attempt)
                    continue
                raise
            except requests.RequestException as exc:
                last_error = error_from_request(
                    exc, t("direct.probe.connection_failed")
                )
                if attempt < 2 and is_transient_error(last_error):
                    self.log_cb(
                        t(
                            "direct.probe.retry_log",
                            attempt=attempt + 1,
                            error=redact_url(str(last_error), 200),
                        )
                    )
                    self._wait_before_retry(
                        retry_wait_seconds(attempt, cap=30.0), attempt
                    )
                    continue
                raise last_error from exc
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
        if last_error is not None:
            raise last_error
        raise DownloadError(t("direct.probe.no_response"), code="probe_failed")

    def _same_device(self, first: Path, second: Path) -> bool:
        try:
            return os.stat(first).st_dev == os.stat(second).st_dev
        except OSError:
            return False

    def _output_dir(self) -> Path:
        output_dir = Path(self.config.download_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    def _ensure_space(self, required: int, phase: str) -> None:
        """Disk doluysa indirmeyi yarım bırakmadan önce anlaşılır hata ver."""
        required = max(0, int(required or 0))
        if required <= 0:
            return
        output_dir = self._output_dir()
        available = free_space(output_dir)
        if available <= 0:
            return
        if required > available:
            raise DiskSpaceError(
                t(
                    "direct.disk.no_space",
                    phase=phase,
                    required=human_size(required),
                    available=human_size(available),
                    folder=output_dir,
                )
            )

    def _check_initial_space(self) -> None:
        if not self.total:
            return
        remaining = max(0, self.total - self._downloaded)
        same_device = self._same_device(self.part_dir, self._output_dir())
        if len(self.segments) > 1:
            # Parçalar tamamlandıktan sonra birleştirme sırasında final dosya
            # için bir kat daha yer gerekir (parçalar silinmeden yazılır).
            required = (remaining + self.total if same_device else self.total) + SPACE_MARGIN
        elif same_device:
            required = remaining + SPACE_MARGIN
        else:
            required = self.total + SPACE_MARGIN
        self._ensure_space(required, t("direct.phase.download"))

    # -------------------------------------------------------------- meta/parts
    def _load_or_create_meta(self) -> None:
        existing = load_json(self.meta_path, None)
        reset = True
        if isinstance(existing, dict):
            same_url = existing.get("url") == self.task.url
            same_total = not self.total or int(existing.get("total") or 0) == self.total
            saved_filename = str(existing.get("filename") or "")
            same_filename = bool(saved_filename) and (
                not self.filename or saved_filename == self.filename
            )
            # Sunucu içeriği değiştiyse yarım parçaları birleştirmeyelim.
            saved_etag = str(existing.get("etag") or "")
            saved_modified = str(existing.get("last_modified") or "")
            saved_md5 = str(existing.get("content_md5") or "")
            if saved_etag or self.etag:
                same_content = bool(saved_etag and self.etag and self.etag == saved_etag)
            elif saved_modified or self.last_modified:
                same_content = bool(
                    saved_modified
                    and self.last_modified
                    and self.last_modified == saved_modified
                )
            elif saved_md5 or self.content_md5:
                same_content = bool(
                    saved_md5 and self.content_md5 and saved_md5 == self.content_md5
                )
            else:
                same_content = False
            if same_url and same_total and same_filename and same_content:
                segments = existing.get("segments") or []
                if isinstance(segments, list) and segments:
                    # Sınırlar mevcut toplamla uyuşuyor mu?
                    valid = True
                    for index, segment in enumerate(segments):
                        try:
                            if int(segment["start"]) < 0 or int(segment["end"]) < int(segment["start"]):
                                valid = False
                                break
                            part = self.part_dir / f"part_{index}"
                            if part.exists() and part.stat().st_size > int(segment["end"]) - int(segment["start"]) + 1:
                                valid = False
                                break
                        except (KeyError, TypeError, ValueError):
                            valid = False
                            break
                    if valid:
                        self.meta = existing
                        # Yeni yanıttaki doğrulama bilgilerini meta'ya işle.
                        if self.etag:
                            existing["etag"] = self.etag
                        if self.last_modified:
                            existing["last_modified"] = self.last_modified
                        if self.content_md5:
                            existing["content_md5"] = self.content_md5
                        self.segments = segments
                        self.filename = str(existing.get("filename") or self.filename)
                        self.total = int(existing.get("total") or self.total)
                        self.final_url = str(existing.get("final_url") or self.final_url)
                        reset = False

        if reset:
            if self.part_dir.exists():
                shutil.rmtree(self.part_dir, ignore_errors=True)
            self.part_dir.mkdir(parents=True, exist_ok=True)
            if self.ranges_supported and self.total >= 1024 * 1024:
                configured = int(self.config.get("connections", 4) or 4)
                # Adaptif: dosya boyutu + ölçülen sunucu gecikmesi + gözlenen
                # hız birlikte değerlendirilir; küçük dosyalar bölünmez.
                count = adaptive_connection_count(
                    self.total,
                    configured,
                    latency_s=self.probe_latency,
                    speed_bps=self._speed,
                )
            else:
                count = 1
            self.segments = plan_segments(self.total, count)
            self.meta = {
                "url": self.task.url,
                "final_url": self.final_url,
                "total": self.total,
                "filename": self.filename,
                "etag": self.etag,
                "last_modified": self.last_modified,
                "content_md5": self.content_md5,
                "ranges_supported": self.ranges_supported,
                "segments": self.segments,
                "created_at": time.time(),
            }
            self._write_meta()

        self._write_meta()
        self._downloaded = sum(self._part_size(index) for index in range(len(self.segments)))
        self._speed_bytes = self._downloaded

    def _write_meta(self) -> None:
        try:
            self.part_dir.mkdir(parents=True, exist_ok=True)
            temp = self.meta_path.with_suffix(".json.tmp")
            with temp.open("w", encoding="utf-8") as handle:
                json.dump(self.meta, handle, ensure_ascii=False, indent=2)
            os.replace(temp, self.meta_path)
        except OSError as exc:
            self.log_cb(t("direct.meta.write_failed", error=exc))

    def _part_path(self, index: int) -> Path:
        return self.part_dir / f"part_{index}"

    def _part_size(self, index: int) -> int:
        try:
            return self._part_path(index).stat().st_size
        except OSError:
            return 0

    # ---------------------------------------------------------------- progress
    def _add_bytes(self, amount: int) -> None:
        with self._lock:
            self._downloaded += amount

    def _adaptive_chunk_size(self) -> int:
        """Mevcut hıza göre okuma parça boyutu."""
        speed = getattr(self, "_speed", 0.0) or 0.0
        if speed >= 5 * 1024 * 1024:
            return 512 * 1024
        if speed >= 1 * 1024 * 1024:
            return 256 * 1024
        return 128 * 1024

    def _iter_content(self, response):
        """Gövdeyi her okumada güncel hıza göre seçilen parça boyutuyla akıtır.

        ``requests.Response.iter_content(chunk_size=...)`` parça boyutunu
        yalnızca bir kez (üretici oluşturulurken) değerlendirir; bu yüzden hız
        arttığında boyut yanıt sonuna kadar 128 KiB'de kalıyordu. Ölçümlerde
        800 Mbit/s bağlantıda bile 128 KiB kullanıldığı görüldü; burada ham
        akıştan her seferinde yeniden hesaplanarak okunur.
        """
        raw = getattr(response, "raw", None)
        read = getattr(raw, "read", None)
        if not callable(read):
            try:
                yield from response.iter_content(chunk_size=self._adaptive_chunk_size())
            except (requests.RequestException, DownloadError):
                raise
            except (
                urllib3_exceptions.HTTPError,
                http.client.HTTPException,
            ) as exc:
                converted = self._stream_read_error(exc)
                if converted is not None:
                    raise converted from exc
                raise
            return
        while True:
            chunk_size = self._adaptive_chunk_size()
            try:
                try:
                    chunk = read(chunk_size, decode_content=True)
                except TypeError:
                    chunk = read(chunk_size)
            except (requests.RequestException, DownloadError):
                raise
            except (
                urllib3_exceptions.HTTPError,
                http.client.HTTPException,
            ) as exc:
                # Ham urllib3 akışı requests'in sarmalayıcı çevirisini atlar;
                # ProtocolError/IncompleteRead/ReadTimeoutError burada tipli
                # indirme hatasına dönüştürülmezse çalışan iş parçacığı sessizce
                # ölür ve parça yarım kalırdı.
                converted = self._stream_read_error(exc)
                if converted is not None:
                    raise converted from exc
                raise
            if not chunk:
                break
            yield chunk

    def _adjust_bytes(self, amount: int) -> None:
        with self._lock:
            self._downloaded = max(0, self._downloaded + amount)

    def _emit_progress(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            downloaded = self._downloaded
        if not force and now - self._last_emit < 0.25:
            return
        elapsed = now - self._speed_time
        if elapsed >= 0.35:
            instant = max(0.0, (downloaded - self._speed_bytes) / elapsed)
            if self._speed <= 0:
                self._speed = instant
            else:
                self._speed = self._speed * 0.65 + instant * 0.35
            self._speed_bytes = downloaded
            self._speed_time = now
        total = self.total
        percent = (downloaded / total * 100.0) if total > 0 else 0.0
        if total > 0 and self._speed > 0:
            eta = int((total - downloaded) / self._speed)
            # Aşırı büyük ETA değerleri arayüzü bozar; makul üst sınıra kırp.
            eta = max(0, min(eta, 24 * 3600))
        else:
            eta = 0
        self._last_emit = now
        try:
            self.progress_cb(downloaded, total, percent, self._speed, eta)
        except Exception:
            pass

    def _set_error(self, error: DownloadError) -> None:
        with self._error_lock:
            if not self._error:
                self._error = error

    def _get_error(self) -> DownloadError | None:
        with self._error_lock:
            return self._error

    # ----------------------------------------------------------------- workers
    def _worker(self, index: int, segment: dict) -> None:
        start = int(segment["start"])
        end = int(segment["end"])
        expected = end - start + 1 if end >= start else 0
        part = self._part_path(index)
        part.parent.mkdir(parents=True, exist_ok=True)
        existing = self._part_size(index)
        if expected and existing > expected:
            try:
                part.unlink()
            except OSError:
                pass
            existing = 0
        if expected and existing >= expected:
            return

        attempt = 0
        retry_after = 0.0
        session = self._new_session()
        try:
            while not self.should_stop():
                retry_after = 0.0
                expected_response_bytes = None
                received_response_bytes = 0
                try:
                    request_start = start + existing
                    if expected and request_start > end:
                        return
                    headers = self._headers()
                    if self.ranges_supported or existing:
                        headers["Range"] = f"bytes={request_start}-{end if end >= 0 else ''}"
                        validator = self.etag or self.last_modified
                        if validator:
                            headers["If-Range"] = validator
                    self._wait_for_throttle()
                    if self.should_stop():
                        return
                    with self._open_safe(
                        session,
                        "get",
                        self.final_url,
                        headers=headers,
                        stream=True,
                        timeout=(20, 90),
                    ) as response:
                        if self.should_stop():
                            return
                        try:
                            validate_url(
                                str(getattr(response, "url", "") or self.final_url),
                                allow_private=self._allow_private(),
                                resolve=True,
                            )
                        except BlockedUrlError as exc:
                            raise PermanentDownloadError(str(exc), code="blocked_url") from exc
                        response_headers = _response_headers(response)
                        status = _response_status(response)
                        if status in RETRYABLE_STATUS:
                            retry_after = parse_retry_after(
                                response_headers.get("Retry-After"),
                                default=min(30, 2 ** attempt),
                            )
                            if status in (429, 503):
                                self._note_throttle(retry_after)
                            raise error_from_http(
                                status,
                                t("direct.part.temp_error", status=status),
                                retry_after=retry_after,
                            )
                        if status == 416:
                            if expected and existing >= expected:
                                return
                            raise PermanentDownloadError(
                                t("direct.part.range_rejected"),
                                code="http_416",
                            )
                        if status not in (200, 206):
                            raise error_from_http(
                                status,
                                t("direct.part.http_status", status=status),
                            )
                        if status == 200:
                            if len(self.segments) > 1 or existing > 0:
                                # Sunucu Range'i yok saydı; tek akışa düş.
                                self.range_failed.set()
                                return
                            self._validate_full_headers(response_headers)
                            mode = "wb"
                        else:
                            content_range = response_headers.get("Content-Range") or ""
                            parsed_range = _parse_content_range(content_range)
                            if (
                                parsed_range is None
                                or parsed_range[2] is None
                                or parsed_range[0] != request_start
                                or (end >= 0 and parsed_range[1] > end)
                                or parsed_range[2] != self.total
                            ):
                                self._set_error(
                                    PermanentDownloadError(
                                        t("direct.part.range_invalid"),
                                        code="invalid_content_range",
                                    )
                                )
                                return
                            expected_response_bytes = (
                                parsed_range[1] - parsed_range[0] + 1
                            )
                            self._validate_partial_headers(
                                response_headers, expected_response_bytes
                            )
                            mode = "ab" if existing > 0 else "wb"
                        if mode == "wb" and existing:
                            self._adjust_bytes(-existing)
                            existing = 0
                        with part.open(mode) as handle:
                            for chunk in self._iter_content(response):
                                if self.should_stop():
                                    return
                                if not chunk:
                                    continue
                                if status == 206:
                                    received_response_bytes += len(chunk)
                                    if received_response_bytes > expected_response_bytes:
                                        raise PermanentDownloadError(
                                            t("direct.part.range_invalid"),
                                            code="invalid_content_range",
                                        )
                                handle.write(chunk)
                                self._add_bytes(len(chunk))
                                self._consume(len(chunk))
                                self._emit_progress()
                                if self.range_failed.is_set():
                                    return
                    if (
                        status == 206
                        and received_response_bytes != expected_response_bytes
                    ):
                        raise TransientDownloadError(
                            t("direct.part.incomplete_response"),
                            code="incomplete_range_response",
                        )
                    size = self._part_size(index)
                    if expected and size >= expected:
                        return
                    if size == existing:
                        # Sunucu ilerleme vermeden bağlantıyı kapattı.
                        raise TransientDownloadError(
                            t("direct.download.stalled"),
                            code="stalled",
                        )
                    existing = size
                    attempt = 0
                except (
                    requests.RequestException,
                    DownloadError,
                    OSError,
                    urllib3_exceptions.HTTPError,
                    http.client.HTTPException,
                ) as exc:
                    if self.should_stop():
                        return
                    if self.range_failed.is_set():
                        return
                    error = self._as_download_error(
                        exc, t("direct.part.prefix", index=index + 1)
                    )
                    if not is_transient_error(error):
                        # 403/404, SSL ve disk hatalarında boşuna geri çekilme.
                        self._set_error(error)
                        return
                    attempt += 1
                    if attempt > MAX_PART_RETRIES:
                        self._set_error(error)
                        return
                    wait = retry_wait_seconds(
                        attempt,
                        retry_after=max(
                            float(retry_after),
                            float(getattr(error, "retry_after", 0.0) or 0.0),
                        ),
                        cap=60.0,
                    )
                    self.log_cb(
                        t(
                            "direct.part.retry_log",
                            index=index + 1,
                            attempt=attempt,
                            total=MAX_PART_RETRIES,
                            wait=wait,
                            error=redact_url(str(error), 200),
                        )
                    )
                    self._wait_before_retry(wait, attempt)
                    existing = self._part_size(index)
        finally:
            session.close()

    def _run_segmented(self) -> None:
        self.status_cb(
            "downloading",
            t("task.detail.downloading_connections", count=len(self.segments)),
        )
        threads = []
        for index, segment in enumerate(self.segments):
            thread = threading.Thread(
                target=self._worker,
                args=(index, segment),
                name=f"videoavci-part-{index}",
                daemon=True,
            )
            thread.start()
            threads.append(thread)
        while any(thread.is_alive() for thread in threads):
            if self.should_stop():
                for thread in threads:
                    thread.join(timeout=1)
                self._write_meta()
                self._check_stop()
                return
            for thread in threads:
                thread.join(timeout=0.15)
        self._write_meta()
        self._check_stop()
        if self.range_failed.is_set():
            # Range desteklenmiyormuş; baştan tek akış indir.
            self.log_cb(t("direct.segmented.fallback_log"))
            shutil.rmtree(self.part_dir, ignore_errors=True)
            self.part_dir.mkdir(parents=True, exist_ok=True)
            self.ranges_supported = False
            self.segments = [{"start": 0, "end": self.total - 1 if self.total else -1}]
            self._downloaded = 0
            self._speed = 0.0
            self._speed_bytes = 0
            self._speed_time = time.monotonic()
            self.meta.update(
                {
                    "ranges_supported": False,
                    "segments": self.segments,
                    "total": self.total,
                }
            )
            self._write_meta()
            self._run_single()
            return
        error = self._get_error()
        if error:
            raise error
        # Tüm parçaların boyutlarını doğrula.
        for index, segment in enumerate(self.segments):
            expected = int(segment["end"]) - int(segment["start"]) + 1
            size = self._part_size(index)
            if expected > 0 and size < expected:
                raise TransientDownloadError(
                    t(
                        "direct.part.incomplete",
                        index=index + 1,
                        size=human_size(size),
                        expected=human_size(expected),
                    ),
                    code="incomplete_part",
                )

    def _run_single(self) -> None:
        self.status_cb("downloading", t("task.status.downloading"))
        part = self._part_path(0)
        part.parent.mkdir(parents=True, exist_ok=True)
        existing = self._part_size(0)
        if self.total and existing > self.total:
            try:
                part.unlink()
            except OSError:
                pass
            existing = 0
            self._downloaded = 0
        if self.total and existing >= self.total:
            return
        attempt = 0
        retry_after = 0.0
        while not self.should_stop():
            retry_after = 0.0
            try:
                headers = self._headers()
                if existing and self.ranges_supported:
                    headers["Range"] = f"bytes={existing}-"
                    validator = self.etag or self.last_modified
                    if validator:
                        headers["If-Range"] = validator
                self._wait_for_throttle()
                if self.should_stop():
                    return
                with self._open_safe(
                    self.session,
                    "get",
                    self.final_url,
                    headers=headers,
                    stream=True,
                    timeout=(20, 90),
                ) as response:
                    if self.should_stop():
                        return
                    try:
                        validate_url(
                            str(getattr(response, "url", "") or self.final_url),
                            allow_private=self._allow_private(),
                            resolve=True,
                        )
                    except BlockedUrlError as exc:
                        raise PermanentDownloadError(str(exc), code="blocked_url") from exc
                    response_headers = _response_headers(response)
                    status = _response_status(response)
                    if status in RETRYABLE_STATUS:
                        retry_after = parse_retry_after(
                            response_headers.get("Retry-After"),
                            default=min(30, 2 ** attempt),
                        )
                        if status in (429, 503):
                            self._note_throttle(retry_after)
                        raise error_from_http(
                            status,
                            t("direct.part.temp_error", status=status),
                            retry_after=retry_after,
                        )
                    if status == 416:
                        if self.total and existing >= self.total:
                            return
                        raise PermanentDownloadError(
                            t("direct.part.range_rejected"),
                            code="http_416",
                        )
                    if status not in (200, 206):
                        raise error_from_http(
                            status,
                            t("direct.probe.http_status", status=status),
                        )
                    if status == 200:
                        if existing:
                            self._adjust_bytes(-existing)
                            existing = 0
                        mode = "wb"
                        self._validate_full_headers(response_headers)
                        content_length = response_headers.get("Content-Length")
                        if content_length and not self.total:
                            try:
                                self.total = int(content_length)
                                self.meta["total"] = self.total
                                self._write_meta()
                            except ValueError:
                                pass
                    else:
                        content_range = response_headers.get("Content-Range") or ""
                        parsed_range = _parse_content_range(content_range)
                        if (
                            parsed_range is None
                            or parsed_range[2] is None
                            or parsed_range[0] != existing
                            or (self.total and parsed_range[2] != self.total)
                        ):
                            raise PermanentDownloadError(
                                t("direct.part.range_invalid"),
                                code="invalid_content_range",
                            )
                        range_start, range_end, range_total = parsed_range
                        if range_total and not self.total:
                            self.total = range_total
                            self.meta["total"] = self.total
                            self._write_meta()
                        expected_response_bytes = range_end - range_start + 1
                        self._validate_partial_headers(
                            response_headers, expected_response_bytes
                        )
                        received_response_bytes = 0
                        self.ranges_supported = True
                        mode = "ab" if existing > 0 else "wb"
                    with part.open(mode) as handle:
                        for chunk in self._iter_content(response):
                            if self.should_stop():
                                return
                            if not chunk:
                                continue
                            if status == 206:
                                received_response_bytes += len(chunk)
                                if received_response_bytes > expected_response_bytes:
                                    raise PermanentDownloadError(
                                        t("direct.part.range_invalid"),
                                        code="invalid_content_range",
                                    )
                            handle.write(chunk)
                            self._add_bytes(len(chunk))
                            self._consume(len(chunk))
                            self._emit_progress()
                    if (
                        status == 206
                        and received_response_bytes != expected_response_bytes
                    ):
                        raise TransientDownloadError(
                            t("direct.part.incomplete_response"),
                            code="incomplete_range_response",
                        )
                size = self._part_size(0)
                if not self.total:
                    # Boyut bilinmeyen akışta bağlantının düzgün kapanması tamamlanma sayılır.
                    return
                if size >= self.total:
                    return
                if size == existing:
                    raise TransientDownloadError(
                        t("direct.download.stalled"),
                        code="stalled",
                    )
                existing = size
                attempt = 0
            except (
                requests.RequestException,
                DownloadError,
                OSError,
                urllib3_exceptions.HTTPError,
                http.client.HTTPException,
            ) as exc:
                if self.should_stop():
                    return
                error = self._as_download_error(exc)
                if not is_transient_error(error):
                    raise error from exc
                attempt += 1
                if attempt > MAX_PART_RETRIES:
                    raise error from exc
                wait = retry_wait_seconds(
                    attempt,
                    retry_after=max(
                        float(retry_after),
                        float(getattr(error, "retry_after", 0.0) or 0.0),
                    ),
                    cap=60.0,
                )
                self.log_cb(
                    t(
                        "direct.retry_log",
                        attempt=attempt,
                        total=MAX_PART_RETRIES,
                        wait=wait,
                        error=redact_url(str(error), 200),
                    )
                )
                self._wait_before_retry(wait, attempt)
                existing = self._part_size(0)

    # ------------------------------------------------------------------- merge
    def _verify_part_sizes(self) -> None:
        """Birleştirme öncesi her parçanın beklenen bayt sayısında olduğunu doğrular."""
        if not self.total:
            return
        for index, segment in enumerate(self.segments):
            expected = int(segment["end"]) - int(segment["start"]) + 1
            if expected <= 0:
                continue
            actual = self._part_size(index)
            if actual != expected:
                raise TransientDownloadError(
                    t(
                        "direct.part.incomplete",
                        index=index + 1,
                        size=human_size(actual),
                        expected=human_size(expected),
                    ),
                    code="incomplete_part",
                )

    def _expected_content_md5(self) -> bytes | None:
        """Sunucunun Content-MD5 başlığını doğrulanmış 16 baytlık özete çevirir."""
        raw = str(self.content_md5 or "").strip()
        if not raw:
            return None
        try:
            decoded = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError, TypeError):
            return None
        return decoded if len(decoded) == 16 else None

    def _remove_failed_output(self, final_path: Path, *, drop_parts: bool) -> None:
        for cleanup_path in (final_path, Path(str(final_path) + ".sha256")):
            try:
                cleanup_path.unlink()
            except OSError:
                pass
        if drop_parts:
            shutil.rmtree(self.part_dir, ignore_errors=True)

    def _merge_parts(self) -> str:
        self.status_cb("processing", t("task.detail.merging"))
        self._verify_part_sizes()
        output_dir = self._output_dir()
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        final_path = unique_path(output_dir, self.filename or f"video-{self.task.id}.mp4")
        copy_required = len(self.segments) > 1 or not self._same_device(
            self._part_path(0), output_dir
        )
        if copy_required and self.total:
            self._ensure_space(self.total + SPACE_MARGIN, t("direct.phase.merge"))
        if len(self.segments) == 1:
            part = self._part_path(0)
            try:
                os.replace(part, final_path)
            except OSError:
                shutil.move(str(part), str(final_path))
        else:
            temp_path = final_path.with_name(final_path.name + ".videoavci.tmp")
            try:
                with temp_path.open("wb") as out_handle:
                    for index in range(len(self.segments)):
                        with self._part_path(index).open("rb") as in_handle:
                            shutil.copyfileobj(in_handle, out_handle, length=1024 * 1024)
                        if self.should_stop():
                            raise DownloadCanceled()
                    out_handle.flush()
                    try:
                        os.fsync(out_handle.fileno())
                    except OSError:
                        pass
                os.replace(temp_path, final_path)
            except Exception as exc:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
                if isinstance(exc, OSError):
                    raise error_from_os(exc, t("direct.merge.failed")) from exc
                raise
        # Bütünlük: boyut beklenenle uyuşmuyorsa bozuk hedef dosyayı bırakma
        # ve parçaları henüz silme; kullanıcı yeniden deneyebilsin.
        if self.total:
            actual_size = -1
            try:
                actual_size = os.path.getsize(final_path)
            except OSError:
                actual_size = -1
            if actual_size != self.total:
                self._remove_failed_output(final_path, drop_parts=False)
                raise TransientDownloadError(
                    t("direct.merge.size_mismatch"),
                    code="size_mismatch",
                )
        expected_md5 = self._expected_content_md5()
        verify_integrity = bool(self.config.get("verify_integrity", True))
        md5_hash = (
            hashlib.md5(usedforsecurity=False) if expected_md5 is not None else None
        )
        sha_hash = hashlib.sha256() if verify_integrity else None
        digest = ""
        if md5_hash is not None or sha_hash is not None:
            try:
                with open(final_path, "rb") as fh:
                    for block in iter(lambda: fh.read(1024 * 1024), b""):
                        if md5_hash is not None:
                            md5_hash.update(block)
                        if sha_hash is not None:
                            sha_hash.update(block)
            except OSError as exc:
                self._remove_failed_output(final_path, drop_parts=False)
                raise error_from_os(exc, t("direct.merge.failed")) from exc
        if expected_md5 is not None and md5_hash is not None:
            if md5_hash.digest() != expected_md5:
                # Bozuk parçaları tekrar birleştirmek anlamsız; temiz bir
                # yeniden indirme için parçaları da kaldır.
                self._remove_failed_output(final_path, drop_parts=True)
                raise TransientDownloadError(
                    t("direct.merge.checksum_mismatch"),
                    code="checksum_mismatch",
                )
        shutil.rmtree(self.part_dir, ignore_errors=True)
        if sha_hash is not None:
            try:
                digest = sha_hash.hexdigest()
                self.log_cb(f"SHA-256: {digest}")
                sidecar = Path(str(final_path) + ".sha256")
                sidecar.write_text(f"{digest}  {Path(final_path).name}\n", encoding="utf-8")
            except Exception as exc:
                self.log_cb(t("direct.integrity.log_failed", error=exc))
        return str(final_path)

    # --------------------------------------------------------------------- run
    def run(self) -> str:
        self._attach_limiter()
        try:
            return self._run()
        finally:
            self._detach_limiter()

    def _run(self) -> str:
        self.status_cb("analyzing", t("task.detail.probing"))
        self.probe()
        self._check_stop()
        self._load_or_create_meta()
        self._check_initial_space()
        self._emit_progress(force=True)
        if self.total and self._downloaded >= self.total:
            self._check_stop()
            return self._merge_parts()
        if len(self.segments) > 1:
            self._run_segmented()
        else:
            self._run_single()
        self._check_stop()
        if self.total:
            downloaded = sum(self._part_size(i) for i in range(len(self.segments)))
            if downloaded < self.total:
                raise TransientDownloadError(
                    t(
                        "direct.download.incomplete",
                        downloaded=human_size(downloaded),
                        total=human_size(self.total),
                    ),
                    code="incomplete_download",
                )
        return self._merge_parts()

    def cleanup(self) -> None:
        self._detach_limiter()
        shutil.rmtree(self.part_dir, ignore_errors=True)
