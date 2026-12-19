"""İndirme kuyruğu, görev yaşam döngüsü ve tarayıcı yakalamaları."""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import requests

from .config import (
    API_HOST,
    API_PORT,
    CAPTURES_FILE,
    PARTS_DIR,
    PROJECT_DIR,
    QUEUE_FILE,
    STATS_FILE,
    VERSION,
    Config,
)
from .binaries import find_ffmpeg, probe_file_details, probe_file_streams
from .direct import (
    DirectDownloader,
    DownloadCanceled as DirectCanceled,
    DownloadPaused as DirectPaused,
    NotDirectError,
    SharedRateLimiter,
)
from .errors import (
    DiskSpaceError,
    DownloadError,
    DrmProtectedError,
    PermanentDownloadError,
    PermissionDeniedError,
)
from .fallback import (
    FallbackCanceled,
    FallbackError,
    FallbackPaused,
    FfmpegDownloader,
)
from .i18n import t
from .models import (
    ACTIVE_STATUSES,
    Capture,
    DownloadTask,
    FINISHED_STATUSES,
    PRIORITY_RANK,
    PRIORITY_VALUES,
    make_capture,
)
from .stats import StatsStore
from .guard_proxy import GuardProxy, GuardProxyError, safe_subprocess_env
from .netguard import BlockedUrlError, safe_get, url_allowed, validate_url
from .probe import MediaProbe, hls_first_segment, probe_bytes
from .sniff import (
    build_download_candidates,
    fetch_dash_candidates,
    fetch_hls_candidates,
    sniff_page,
)
from .utils import (
    AUDIO_EXTENSIONS,
    MEDIA_EXTENSIONS,
    USER_AGENT,
    atomic_write_json,
    clean_error,
    cookies_file_path,
    file_size,
    is_http_url,
    is_junk_capture_url,
    is_manifest_url,
    is_transient_error,
    is_youtube_url,
    load_json,
    media_category,
    normalize_url,
    now,
    redact_text,
    redact_url,
    requests_proxies,
    unique_path,
    url_extension,
)
from .ytdlp import (
    DownloadCanceled as YtCanceled,
    DownloadPaused as YtPaused,
    YtDlpDownloader,
    secure_header_config,
    ssl_verify_args,
    youtube_extra_args,
    ytdlp_base_command,
    ytdlp_version,
)

log = logging.getLogger("videoavci.manager")

# ffprobe ile ilk parçayı incelerken belleğe en fazla bu kadar veri alınır.
# HLS/DASH parçaları genellikle birkaç yüz KB'tır; bozuk/çok büyük parçalar
# uygulamanın belleğini şişirmesin.
PROBE_MAX_BYTES = 4 * 1024 * 1024

# Yakalama analizleri sınırlı sayıda işçiyle yürütülür. Her yakalama için ayrı
# iş parçacığı açmak, yüzlerce yakalama biriktiğinde uygulamayı yoruyordu.
# Yakalanan videoların metadata'sını paralel çözümlemek için worker sayısı.
# I/O ağırlıklı iş; orta seviye donanımda 4 makul bir denge (daha fazlası
# tarayıcı köprüsünü ve diski gereksiz yere zorlar).
PROBE_WORKERS = 4
PROBE_MAX_AGE = 24 * 60 * 60

# yt-dlp/doğrudan indirme başarısız olduğunda ffmpeg yedeğiyle denenecek en
# fazla aday sayısı. Sayfa taraması onlarca reklam/önizleme bağlantısı
# döndürebilir; sınır, kullanıcıyı dakikalarca bekletmeden en iyi adayları
# denemeyi garanti eder.
MAX_FALLBACK_CANDIDATES = 8

# Geçici ağ hatalarında görev otomatik olarak yeniden kuyruğa alınır.
AUTO_RETRY_BASE_DELAY = 15
AUTO_RETRY_MAX_DELAY = 120
AUTO_RETRY_RETRY_AFTER_CAP = 300

# Yerleşik probe için indirilen azami örnek boyutu ve range ile okunacak kuyruk.
PROBE_TAIL_BYTES = 4 * 1024 * 1024
PROBE_MAX_REDIRECTS = 5

# Disk üzerindeki kuyruk dosyasında görev başına saklanan azami günlük boyutu.
# Tam günlük bellekte tutulur; diske yazılan kopya kısaltılarak queue.json'un
# yüzlerce görevle megabaytlara şişmesi engellenir.
SAVED_LOG_LIMIT = 2000

# snapshot() önbelleği süresi (saniye). Arayüz her 700 ms'de bir durumu
# sorar; önbellekle tekrarlayan serileştirme engellenir.
# UI anlık görüntü önbelleği: çok kısa TTL arayüzü akıcı tutar, çok uzun
# TTL eski sayaçlar gösterir. 0.15s denge noktası.
SNAPSHOT_CACHE_TTL = 0.15


@dataclass
class _ProbeSample:
    """Yakalama analizi için indirilen sınırlı medya örneği."""

    data: bytes = b""
    text: str = ""
    final_url: str = ""
    content_type: str = ""
    manifest: MediaProbe | None = None
    tail: bytes = b""


def capture_needs_probe(capture: Capture, now_value: float | None = None) -> bool:
    """Yakalamanın çözünürlük/ses analizine ihtiyacı olup olmadığını söyler."""
    if capture.media_kind not in {"", "video", "manifest"}:
        return False
    probed_at = float(getattr(capture, "probed_at", 0.0) or 0.0)
    if probed_at <= 0:
        return True
    current = time.time() if now_value is None else float(now_value)
    return (current - probed_at) >= PROBE_MAX_AGE


def auto_retry_delay(attempt: int) -> int:
    """Yeniden deneme sayısına göre üstel geri çekilme süresi (saniye)."""
    attempt = max(1, int(attempt))
    return min(AUTO_RETRY_MAX_DELAY, AUTO_RETRY_BASE_DELAY * (2 ** (attempt - 1)))


def prune_orphan_parts(
    parts_dir: Path,
    known_ids: set[str],
    min_age_seconds: float = 0.0,
) -> list[str]:
    """Kuyrukta karşılığı olmayan geçici indirme klasörlerini siler.

    Uygulama çökerse veya görev kuyruktan kaldırılırsa ``parts`` altında
    sahipsiz parçalar kalabilir. Yalnızca bilinen görev kimliklerine ait
    olmayan klasörlere dokunulur; çok yeni klasörler yarış koşullarına karşı
    ``min_age_seconds`` ile korunabilir.
    """
    removed: list[str] = []
    try:
        entries = list(Path(parts_dir).iterdir())
    except FileNotFoundError:
        return removed
    except OSError:
        return removed
    cutoff = time.time() - max(0.0, float(min_age_seconds))
    for entry in entries:
        try:
            if not entry.is_dir() or entry.is_symlink():
                continue
            if entry.name in known_ids:
                continue
            if min_age_seconds and entry.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
        except OSError:
            continue
    return removed


class TaskPaused(Exception):
    pass


class TaskCanceled(Exception):
    pass


class DownloadManager:
    def __init__(self, config: Config):
        self.config = config
        self.lock = threading.RLock()
        self.tasks: dict[str, DownloadTask] = {}
        self.captures: list[Capture] = []
        self.controllers: dict[str, Any] = {}
        self.active_ids: set[str] = set()
        self.threads: dict[str, threading.Thread] = {}
        self.pause_requested: set[str] = set()
        self.cancel_requested: set[str] = set()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._last_save = 0.0
        self._shutting_down = False
        self._finish_action_done = False
        self._ytdlp_version_cache: str | None = None
        self._probe_queue: queue.Queue[str] = queue.Queue()
        self._probe_enqueued: set[str] = set()
        self._probe_pending: set[str] = set()
        self._snapshot_cache: dict[str, Any] | None = None
        self._snapshot_cache_time: float = 0.0
        # Eşzamanlı doğrudan indirmeler arasında toplam hız limitini paylaştır.
        try:
            _limit = int(config.get("speed_limit_kbps", 0) or 0)
        except (TypeError, ValueError):
            _limit = 0
        self.bandwidth_limiter = SharedRateLimiter(_limit)
        self.stats_store = StatsStore(STATS_FILE)
        self._load()
        for index in range(PROBE_WORKERS):
            threading.Thread(
                target=self._probe_worker,
                name=f"videoavci-probe-{index + 1}",
                daemon=True,
            ).start()
        for _capture in list(self.captures):
            self._schedule_probe(_capture.id)
        self._scheduler = threading.Thread(
            target=self._scheduler_loop,
            name="videoavci-scheduler",
            daemon=True,
        )
        self._scheduler.start()

    # ------------------------------------------------------------------ load/save
    def _load(self) -> None:
        stored_tasks = load_json(QUEUE_FILE, [])
        if isinstance(stored_tasks, dict):
            stored_tasks = stored_tasks.get("tasks", [])
        if isinstance(stored_tasks, list):
            for item in stored_tasks:
                if not isinstance(item, dict):
                    continue
                try:
                    task = DownloadTask.from_dict(item)
                except Exception:
                    continue
                if not is_http_url(task.url):
                    continue
                if task.kind != "page" and is_junk_capture_url(task.url):
                    # Eski eklentinin yakaladığı altyazı/embed sayfası gibi
                    # video olmayan görevleri kuyrukta tutma.
                    continue
                if task.status in ACTIVE_STATUSES or task.status == "starting":
                    task.status = "paused"
                    task.auto_resume = True
                if task.status == "paused" and task.auto_resume and self.config.get("auto_resume", True):
                    task.status = "queued"
                try:
                    task.retry_count = max(0, int(task.retry_count or 0))
                except (TypeError, ValueError):
                    task.retry_count = 0
                try:
                    task.available_at = max(0.0, float(task.available_at or 0.0))
                except (TypeError, ValueError):
                    task.available_at = 0.0
                task.speed = 0.0
                task.eta = 0
                task.updated_at = now()
                self.tasks[task.id] = task

        stored_captures = load_json(CAPTURES_FILE, [])
        if isinstance(stored_captures, list):
            seen: set[str] = set()
            for item in stored_captures:
                if not isinstance(item, dict):
                    continue
                try:
                    capture = Capture.from_dict(item)
                except Exception:
                    continue
                if not is_http_url(capture.url) or capture.url in seen:
                    continue
                if is_junk_capture_url(capture.url):
                    # Eski eklentilerden kaydedilmiş altyazı/embed gibi video
                    # olmayan yakalamaları listede tutma.
                    continue
                try:
                    capture.probed_at = max(0.0, float(capture.probed_at or 0.0))
                except (TypeError, ValueError):
                    capture.probed_at = 0.0
                DownloadManager._normalize_capture_role_label(capture)
                seen.add(capture.url)
                self.captures.append(capture)
            self.captures.sort(key=lambda capture: capture.created_at, reverse=True)
            self.captures = self.captures[:200]

        # Kuyrukta artık bulunmayan görevlerin yarım parçalarını temizle.
        removed = prune_orphan_parts(PARTS_DIR, set(self.tasks), min_age_seconds=60.0)
        if removed:
            log.info("Sahipsiz indirme parçaları temizlendi: %s", ", ".join(sorted(removed)))
        self._prune_history_locked()

    def _prune_history_locked(self) -> None:
        """Tamamlanmış/hatalı görevlerden yalnızca son ``history_limit`` tanesini tutar.

        Diskteki kuyruk dosyasının sınırsız büyümesini engeller. İndirilen
        dosyalar silinmez; yalnızca kuyruk kaydı düşer. ``0`` sınırsız demektir.
        """
        try:
            limit = int(self.config.get("history_limit", 200))
        except (TypeError, ValueError):
            limit = 200
        if limit <= 0:
            return
        finished = [
            task
            for task in self.tasks.values()
            if task.status in FINISHED_STATUSES and task.id not in self.active_ids
        ]
        if len(finished) <= limit:
            return
        finished.sort(key=lambda task: task.updated_at, reverse=True)
        for task in finished[limit:]:
            self.tasks.pop(task.id, None)

    def _save_locked(self, throttle: bool = False) -> None:
        if self._shutting_down:
            throttle = False
        if throttle and time.monotonic() - self._last_save < 3.0:
            return
        try:
            self._prune_history_locked()
            tasks = []
            for task in self.tasks.values():
                data = task.to_dict()
                tail = data.get("log_tail") or ""
                if len(tail) > SAVED_LOG_LIMIT:
                    data["log_tail"] = tail[-SAVED_LOG_LIMIT:]
                tasks.append(data)
            atomic_write_json(QUEUE_FILE, tasks)
            captures = [capture.to_dict() for capture in self.captures]
            atomic_write_json(CAPTURES_FILE, captures)
            store = getattr(self, "stats_store", None)
            if store is not None:
                store.save()
            self._last_save = time.monotonic()
        except Exception as exc:
            log.exception("Durum kaydedilemedi: %s", exc)

    def save_now(self) -> None:
        with self.lock:
            self._save_locked(throttle=False)

    # ------------------------------------------------------------------- helpers
    def _snapshot_locked(self, task: DownloadTask) -> dict[str, Any]:
        return task.snapshot()

    def get_task(self, task_id: str) -> DownloadTask | None:
        with self.lock:
            return self.tasks.get(task_id)

    def snapshot(self) -> dict[str, Any]:
        current = time.monotonic()
        cache = getattr(self, "_snapshot_cache", None)
        cache_time = getattr(self, "_snapshot_cache_time", 0.0)
        if (
            cache is not None
            and current - cache_time < SNAPSHOT_CACHE_TTL
        ):
            return cache
        with self.lock:
            tasks = [task.snapshot() for task in self.tasks.values()]
            captures = [capture.to_dict() for capture in self.captures]
            active = sum(1 for task in self.tasks.values() if task.status in ACTIVE_STATUSES)
            queued = sum(1 for task in self.tasks.values() if task.status == "queued")
            completed = sum(1 for task in self.tasks.values() if task.status == "completed")
            errors = sum(1 for task in self.tasks.values() if task.status == "error")
            speed = sum(task.speed for task in self.tasks.values() if task.status in ACTIVE_STATUSES)
            current_time = time.time()
            retrying = sum(
                1
                for task in self.tasks.values()
                if task.status == "queued" and float(task.available_at or 0.0) > current_time
            )
            result = {
                "tasks": tasks,
                "captures": captures,
                "active": active,
                "queued": queued,
                "completed": completed,
                "errors": errors,
                "retrying": retrying,
                "speed": speed,
                "capture_count": len(captures),
                "capture_paused": bool(self.config.get("capture_paused", False)),
            }
        self._snapshot_cache = result
        self._snapshot_cache_time = current
        return result

    def stats(self) -> dict[str, Any]:
        with self.lock:
            current = time.time()
            result = {
                "active": sum(1 for task in self.tasks.values() if task.status in ACTIVE_STATUSES),
                "queued": sum(1 for task in self.tasks.values() if task.status == "queued"),
                "retrying": sum(
                    1
                    for task in self.tasks.values()
                    if task.status == "queued" and float(task.available_at or 0.0) > current
                ),
                "completed": sum(1 for task in self.tasks.values() if task.status == "completed"),
                "errors": sum(1 for task in self.tasks.values() if task.status == "error"),
                "captures": len(self.captures),
                "speed": sum(task.speed for task in self.tasks.values() if task.status in ACTIVE_STATUSES),
            }
        store = getattr(self, "stats_store", None)
        if store is not None:
            try:
                summary = store.summary()
                for key, value in summary.items():
                    if key != "daily":
                        result[key] = value
                result["daily"] = summary.get("daily", [])
            except Exception:
                log.exception("İstatistik özeti alınamadı")
        return result

    def detailed_stats(self) -> dict[str, Any]:
        """İstatistik ekranı için günlük seri ve toplamları döner."""
        return self.stats()

    def health(self) -> dict[str, Any]:
        stats = self.stats()
        return {
            "ok": True,
            "app": "VideoAvci",
            "version": VERSION,
            "ytdlp": self.ytdlp_version(),
            "api": f"http://{API_HOST}:{API_PORT}",
            "download_dir": str(self.config.download_dir),
            "capture_paused": bool(self.config.get("capture_paused", False)),
            "token_required": bool(str(self.config.get("api_token", "") or "").strip()),
            **stats,
        }

    def ytdlp_version(self) -> str:
        if self._ytdlp_version_cache is None:
            self._ytdlp_version_cache = ytdlp_version()
        return self._ytdlp_version_cache

    def update_ytdlp(self, callback: Callable[[bool, str], None]) -> None:
        """Bağımlılıkları SHA-256 kilitli requirements.lock üzerinden günceller."""
        lock_path = Path(PROJECT_DIR) / "requirements.lock"

        def worker() -> None:
            try:
                if lock_path.is_symlink() or not lock_path.is_file():
                    callback(False, f"Bağımlılık kilidi bulunamadı: {lock_path.name}")
                    return
                if lock_path.stat().st_size > 2 * 1024 * 1024:
                    callback(False, "Bağımlılık kilidi beklenenden büyük.")
                    return
                env = safe_subprocess_env()
                for key in list(env):
                    if key.upper().startswith("PIP_"):
                        env.pop(key, None)
                env.update(
                    {
                        "PIP_CONFIG_FILE": os.devnull,
                        "PIP_NO_INPUT": "1",
                        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                    }
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pip",
                        "--isolated",
                        "install",
                        "--no-input",
                        "--disable-pip-version-check",
                        "--no-deps",
                        "--only-binary=:all:",
                        "--require-hashes",
                        "--upgrade",
                        "-r",
                        str(lock_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=300,
                    env=env,
                )
                output = (result.stdout or "") + "\n" + (result.stderr or "")
                output = redact_text(output.strip()[-1500:], 1500)
                if result.returncode == 0:
                    self._ytdlp_version_cache = None
                callback(result.returncode == 0, output)
            except Exception as exc:
                callback(False, redact_text(str(exc), 500))

        threading.Thread(target=worker, name="videoavci-ytdlp-update", daemon=True).start()

    # --------------------------------------------------------------- task actions
    def _add_task_locked(
        self,
        url: str,
        quality: str | None = None,
        kind: str = "auto",
        title: str = "",
        page_url: str = "",
        referer: str = "",
        priority: str = "normal",
    ) -> DownloadTask:
        quality = quality or str(self.config.get("default_quality", "best") or "best")
        priority = str(priority or "normal").strip().lower()
        if priority not in PRIORITY_VALUES:
            priority = "normal"
        task = DownloadTask(
            url=url,
            title=title.strip(),
            page_url=page_url.strip(),
            kind=kind if kind in {"auto", "page", "direct", "hls", "dash"} else "auto",
            quality=quality,
            status="queued",
            referer=referer.strip(),
            auto_resume=True,
            priority=priority,
        )
        self.tasks[task.id] = task
        # Yeni görev geldiğinde bitiş eylemi yeniden tetiklenebilir olmalı.
        self._finish_action_done = False
        return task

    def add_url(
        self,
        url: str,
        quality: str | None = None,
        kind: str = "auto",
        title: str = "",
        page_url: str = "",
        referer: str = "",
        priority: str = "normal",
    ) -> tuple[DownloadTask, bool]:
        url = normalize_url(url)
        if not is_http_url(url):
            raise ValueError("Geçerli bir http/https bağlantısı girin.")
        validate_url(url, allow_private=self._allow_local_network(), resolve=True)
        with self.lock:
            self._snapshot_cache = None
            for existing in self.tasks.values():
                if existing.url == url and existing.status not in {"completed", "canceled"}:
                    return existing, True
            task = self._add_task_locked(
                url, quality, kind, title, page_url, referer, priority
            )
            self._save_locked()
            self._wake.set()
            log.info("Görev eklendi: %s %s", task.id, redact_url(url))
            return task, False

    def _allow_local_network(self) -> bool:
        try:
            return bool(self.config.get("allow_local_network", False))
        except Exception:
            return False

    def _allow_silent_video(self) -> bool:
        try:
            return bool(self.config.get("allow_silent_video", False))
        except Exception:
            return False

    def add_urls(self, urls: list[str], quality: str | None = None) -> tuple[int, int, int]:
        """Birden çok bağlantıyı tek kilitle kuyruğa ekler.

        Dönen değer: ``(eklenen, zaten kuyrukta, geçersiz)``. Toplu eklemede
        her URL için ayrı kuyruk dosyası yazılmaz; tek kayıt yapılır.
        """
        added = duplicate = invalid = 0
        with self.lock:
            existing_urls = {
                task.url
                for task in self.tasks.values()
                if task.status not in {"completed", "canceled"}
            }
            for raw in urls:
                url = normalize_url(str(raw or ""))
                if not is_http_url(url):
                    invalid += 1
                    continue
                try:
                    validate_url(
                        url,
                        allow_private=self._allow_local_network(),
                        resolve=True,
                    )
                except BlockedUrlError:
                    invalid += 1
                    continue
                if url in existing_urls:
                    duplicate += 1
                    continue
                self._add_task_locked(url, quality=quality)
                existing_urls.add(url)
                added += 1
            if added:
                self._save_locked()
                self._wake.set()
        if added:
            log.info("Toplu ekleme: %s yeni görev", added)
        return added, duplicate, invalid

    def add_capture(self, payload: dict[str, Any]) -> tuple[Capture, bool]:
        capture = make_capture(payload)
        capture.url = normalize_url(capture.url)
        if not is_http_url(capture.url):
            raise ValueError("Geçerli bir medya bağlantısı yok.")
        validate_url(
            capture.url,
            allow_private=self._allow_local_network(),
            resolve=True,
        )
        if capture.page_url and not is_http_url(capture.page_url):
            capture.page_url = ""
        page_url_norm = (capture.page_url or "").lower()
        # Instagram tekil medya sayfalarında (Reels/gönderi) onlarca varyant
        # isteği yakalanır. Aynı sayfa için daha önce yakalama varsa yenisini
        # ekleme; böylece "Yakalananlar" listesi aynı sayfa ile dolmaz.
        is_instagram_single = (
            "instagram.com" in page_url_norm
            and ("/reels/" in page_url_norm or "/reel/" in page_url_norm or "/p/" in page_url_norm)
        )
        with self.lock:
            self._snapshot_cache = None
            if is_instagram_single:
                for existing in self.captures:
                    if existing.page_url == capture.page_url:
                        if capture.title and not existing.title:
                            existing.title = capture.title
                        if capture.page_title and not existing.page_title:
                            existing.page_title = capture.page_title
                        if capture.size and not existing.size:
                            existing.size = capture.size
                        self._save_locked()
                        return existing, True
            for existing in self.captures:
                if existing.url == capture.url:
                    # Daha iyi başlık/boyut bilgisi geldiyse güncelle.
                    if capture.title and not existing.title:
                        existing.title = capture.title
                    if capture.page_title and not existing.page_title:
                        existing.page_title = capture.page_title
                    if capture.size and not existing.size:
                        existing.size = capture.size
                    if capture.kind and existing.kind == "direct":
                        existing.kind = capture.kind
                    if not existing.media_kind:
                        existing.media_kind = capture.media_kind
                    self._save_locked()
                    self._schedule_probe(existing.id)
                    return existing, True
            self.captures.insert(0, capture)
            self.captures = self.captures[:200]
            self._save_locked()
            log.info("Yakalama eklendi: %s", redact_url(capture.url, 160))
            self._schedule_probe(capture.id)
            return capture, False

    @staticmethod
    def _resolution_from_url(url: str) -> str:
        match = re.search(r"(2160|1440|1080|720|480|360|240)", url or "")
        if match:
            return f"{match.group(1)}p"
        return ""

    def _read_probe_response(
        self,
        session: requests.Session,
        url: str,
        headers: dict[str, str],
        *,
        byte_range: str = "",
    ):
        """Tek bir probe yanıtını sınırlı boyutta okur."""
        request_headers = dict(headers)
        if byte_range:
            request_headers["Range"] = byte_range
        with safe_get(
            session,
            url,
            allow_private=self._allow_local_network(),
            headers=request_headers,
            timeout=(10, 20),
            stream=True,
        ) as response:
            if response.status_code not in (200, 206):
                return None
            response_headers = getattr(response, "headers", {}) or {}
            content_type = str(response_headers.get("Content-Type") or "")
            content_length = str(response_headers.get("Content-Length") or "")
            content_range = str(response_headers.get("Content-Range") or "")
            total = 0
            match = re.search(r"/\s*(\d+)\s*$", content_range)
            if match:
                total = int(match.group(1))
            elif content_length:
                try:
                    total = int(content_length)
                except ValueError:
                    total = 0
            data = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                data.extend(chunk)
                if len(data) > PROBE_MAX_BYTES:
                    # Beklenenden büyük parçayı belleğe almayalım.
                    return None
            return (
                bytes(data),
                str(getattr(response, "url", "") or url),
                content_type,
                total,
            )

    def _proxies(self) -> dict[str, str]:
        """Yapılandırılmış proxy'yi ``requests`` biçiminde döner."""
        try:
            return requests_proxies(self.config.get("proxy", ""))
        except Exception:
            return {}

    def _fetch_probe_sample(
        self, url: str, referer: str = ""
    ) -> _ProbeSample | None:
        """HLS/DASH/MP4/TS/WebM için sınırlı bir analiz örneği indirir."""
        headers = {
            "Referer": referer or url,
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        session = requests.Session()
        proxies = self._proxies()
        if proxies:
            session.proxies.update(proxies)
        current = url
        visited: set[str] = set()
        init_data = b""
        manifest: MediaProbe | None = None
        try:
            for _ in range(PROBE_MAX_REDIRECTS):
                if current in visited:
                    return None
                visited.add(current)
                result = self._read_probe_response(session, current, headers)
                if result is None:
                    return _ProbeSample(init_data, "", current, "", manifest)
                data, final_url, content_type, total = result
                text = data.decode("utf-8", errors="replace") if data else ""

                if data.lstrip().startswith(b"#EXTM3U") or "mpegurl" in content_type.lower():
                    manifest = probe_bytes(data, text, final_url) or manifest
                    if "#EXT-X-STREAM-INF:" in text.upper():
                        return _ProbeSample(b"", text, final_url, content_type, manifest)
                    init_uri, segment_uri = hls_first_segment(text)
                    if init_uri:
                        init_result = self._read_probe_response(
                            session, urljoin(final_url, init_uri), headers
                        )
                        if init_result is not None:
                            init_data = init_result[0]
                    if not segment_uri:
                        return _ProbeSample(
                            init_data, "", final_url, content_type, manifest
                        )
                    current = urljoin(final_url, segment_uri)
                    continue

                if b"<MPD" in data[:4096]:
                    manifest = probe_bytes(data, text, final_url) or manifest
                    return _ProbeSample(data, text, final_url, content_type, manifest)

                # Doğrudan dosya: moov/kuyruk bilgisi için son baytları da al.
                tail = b""
                if total > len(data) and total > 0:
                    tail_start = max(0, total - PROBE_TAIL_BYTES)
                    tail_result = self._read_probe_response(
                        session,
                        final_url,
                        headers,
                        byte_range=f"bytes={tail_start}-",
                    )
                    if tail_result is not None:
                        tail = tail_result[0]
                payload = init_data + data if init_data else data
                return _ProbeSample(
                    payload,
                    text if not init_data else "",
                    final_url,
                    content_type,
                    manifest,
                    tail,
                )
            return _ProbeSample(init_data, "", current, "", manifest)
        except BlockedUrlError:
            raise
        except Exception:
            return None
        finally:
            session.close()

    def _fetch_first_segment(self, url: str, referer: str = "") -> bytes | None:
        """Geriye uyumluluk için ilk analiz örneğinin baytlarını döner."""
        sample = self._fetch_probe_sample(url, referer)
        return sample.data if sample and sample.data else None

    def _schedule_probe(self, capture_id: str) -> None:
        """Yakalamayı sınırlı işçi havuzuna ekler; aynı kimliği iki kez eklemez."""
        with self.lock:
            if capture_id in self._probe_enqueued or capture_id in self._probe_pending:
                return
            capture = next((item for item in self.captures if item.id == capture_id), None)
            if capture is None or not capture_needs_probe(capture):
                return
            self._probe_enqueued.add(capture_id)
            self._probe_queue.put(capture_id)

    def _probe_worker(self) -> None:
        while not self._stop.is_set():
            try:
                capture_id = self._probe_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            with self.lock:
                self._probe_enqueued.discard(capture_id)
                self._probe_pending.add(capture_id)
            try:
                self._probe_capture(capture_id)
            except Exception:
                log.exception("Yakalama analizi beklenmedik şekilde durdu: %s", capture_id)
            finally:
                self._probe_queue.task_done()

    @staticmethod
    def _probe_with_ffprobe(data: bytes) -> MediaProbe | None:
        """Son çare olarak ffprobe (yoksa ffmpeg) ile akış bilgisi çıkarır."""
        if not data:
            return None
        fd, tmp_path = tempfile.mkstemp(prefix="va_probe_", suffix=".bin")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            return None
        try:
            return probe_file_details(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    @staticmethod
    def _probe_file_streams(path: str) -> tuple[bool, bool] | None:
        """Yerel dosyadaki gerçek ses/görüntü akışlarını ffprobe ile döndürür.

        Kapak resmi gibi ``attached_pic`` görüntü akışları video sayılmaz.
        ffprobe yoksa gömülü ffmpeg'in ``-i`` çıktısı kullanılır; o da yoksa
        veya dosya okunamazsa ``None`` döner.
        """
        if not path:
            return None
        return probe_file_streams(path)

    def _config_value(self, key: str, default: Any = None) -> Any:
        config = getattr(self, "config", None)
        if config is None:
            return default
        try:
            if hasattr(config, "get"):
                return config.get(key, default)
            return getattr(config, key, default)
        except Exception:
            return default

    def _probe_guard_proxy(self) -> GuardProxy:
        return GuardProxy(
            allow_private=self._allow_local_network(),
            upstream_proxy=str(self._config_value("proxy", "") or ""),
            ssl_verify=bool(self._config_value("ssl_verify", True)),
        )

    def _probe_with_ytdlp(self, url: str, referer: str) -> MediaProbe | None:
        """Yerleşik ayrıştırıcı yetersizse yt-dlp meta verisini kullanır."""
        if not url:
            return None
        from .utils import USER_AGENT

        try:
            validate_url(
                url,
                allow_private=self._allow_local_network(),
                resolve=True,
            )
        except BlockedUrlError:
            return None
        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-playlist",
            "--no-warnings",
            "--socket-timeout",
            "20",
            "--user-agent",
            USER_AGENT,
            "--dump-single-json",
        ]
        cmd += youtube_extra_args(url, config=getattr(self, "config", None))
        cmd += ssl_verify_args(getattr(self, "config", None))
        try:
            with secure_header_config(
                {"Referer": referer} if referer else None
            ) as header_args:
                with self._probe_guard_proxy() as guard:
                    cmd += header_args
                    cmd += ["--proxy", guard.url]
                    cmd += [url]
                    result = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=45,
                        env=safe_subprocess_env(),
                    )
        except (OSError, subprocess.SubprocessError, GuardProxyError):
            return None
        if result.returncode != 0 or not result.stdout.strip():
            return None
        try:
            info = json.loads(result.stdout)
        except (ValueError, TypeError):
            return None

        formats = info.get("formats") or [info]
        has_video = any(
            str(format_info.get("video_ext") or "").lower() not in ("", "none")
            for format_info in formats
        ) or str(info.get("video_ext") or "").lower() not in ("", "none")
        has_audio = any(
            str(format_info.get("audio_ext") or "").lower() not in ("", "none")
            for format_info in formats
        ) or str(info.get("audio_ext") or "").lower() not in ("", "none")
        heights = sorted(
            {
                int(format_info.get("height"))
                for format_info in formats
                if isinstance(format_info.get("height"), int)
                and format_info.get("height")
            },
            reverse=True,
        )
        drm = bool(info.get("_has_drm") or info.get("has_drm"))
        drm = drm or any(bool(format_info.get("has_drm")) for format_info in formats)
        return MediaProbe(
            has_video=has_video,
            has_audio=has_audio,
            height=heights[0] if heights else 0,
            heights=tuple(heights),
            drm=drm,
            source="yt-dlp",
        )

    def _apply_probe(
        self,
        capture_id: str,
        probe: MediaProbe | None,
        original_kind: str,
        original_media_kind: str,
        url: str,
    ) -> None:
        """Analiz sonucunu yakalamaya işler; bilinmeyen alanları korur."""
        if probe is None:
            return
        has_video = probe.has_video
        has_audio = probe.has_audio
        media_known = (
            probe.video_known
            or probe.audio_known
            or has_video
            or has_audio
        )
        if not media_known and not probe.drm:
            # Hiçbir bilgi çıkmadıysa yalnızca URL ipucunu kullan.
            media_info = self._resolution_from_url(url)
            new_kind = ""
        else:
            is_manifest = original_kind in {"hls", "dash"}
            if is_manifest:
                # HLS/DASH yayınları ses ve görüntüyü ayrı medya listeleri
                # hâlinde sunabilir. Rolü kesinleşen akışları "manifest"
                # yerine gerçek türleriyle etiketle; böylece listede
                # "SES (sadece)" ile "GÖRÜNTÜ ... sessiz" ayrımı net görünür
                # ve indirirken tamamlayıcı akış eşleştirilebilir.
                if has_video and has_audio and probe.video_known and probe.audio_known:
                    new_kind = "av"
                elif has_video and not has_audio and probe.audio_known:
                    new_kind = "video"
                elif has_audio and not has_video and probe.video_known:
                    new_kind = "audio"
                else:
                    new_kind = "manifest"
            elif has_video and has_audio:
                new_kind = "av"
            elif has_video:
                new_kind = "video"
            elif has_audio:
                new_kind = "audio"
            else:
                new_kind = original_media_kind or ""

            media_info = ""
            if probe.heights and len(probe.heights) > 1:
                media_info = f"çoklu ({probe.heights[0]}p)"
            elif probe.height:
                media_info = f"{probe.height}p"
            elif has_audio and not has_video:
                media_info = "ses"

            if is_manifest and has_video and not has_audio and probe.audio_known:
                # Video-only HLS/DASH: etikette "sessiz" bilgisini koru.
                media_info = (
                    f"{media_info} · sessiz".strip(" ·") if media_info else "sessiz"
                )
            if not media_info:
                media_info = self._resolution_from_url(url)

        with self.lock:
            capture = next((item for item in self.captures if item.id == capture_id), None)
            if capture is None:
                return
            changed = False
            if new_kind and capture.media_kind != new_kind:
                capture.media_kind = new_kind
                changed = True
            if media_info and capture.media_info != media_info:
                capture.media_info = media_info
                changed = True
            if probe.drm and not capture.drm:
                capture.drm = True
                changed = True
            if changed:
                self._save_locked()

    def _probe_capture(self, capture_id: str) -> None:
        try:
            with self.lock:
                capture = next((item for item in self.captures if item.id == capture_id), None)
                if capture is None:
                    return
                url = capture.url
                referer = capture.referer or capture.page_url
                original_kind = capture.kind
                original_media_kind = capture.media_kind
            if not url:
                return

            probe = MediaProbe(video_known=False, audio_known=False)
            try:
                sample = self._fetch_probe_sample(url, referer)
            except BlockedUrlError:
                # Engellenen hedefte yt-dlp dahil hiçbir ağ denemesi yapma.
                return
            if sample is not None:
                # Manifest ve indirilen örnek birbirini tamamlar (ör. HLS init
                # haritası ses/görüntü bilgisini, segment ise çözünürlüğü verir).
                probe = probe.merged(sample.manifest)
                if sample.data:
                    probe = probe.merged(
                        probe_bytes(sample.data, sample.text, sample.final_url or url)
                    )
                if sample.tail:
                    probe = probe.merged(probe_bytes(sample.tail))

            is_text_sample = False
            if sample is not None and sample.data:
                head = sample.data[:256].lstrip().lower()
                is_text_sample = head.startswith(b"#extm3u") or b"<mpd" in head

            if not probe.complete and sample is not None and not is_text_sample:
                probe = probe.merged(self._probe_with_ffprobe(sample.data))

            if not probe.complete:
                probe = probe.merged(self._probe_with_ytdlp(url, referer))

            self._apply_probe(
                capture_id,
                probe,
                original_kind,
                original_media_kind,
                url,
            )
        except Exception:
            log.debug("Medya sondası başarısız: %s", capture_id, exc_info=True)
        finally:
            with self.lock:
                capture = next((item for item in self.captures if item.id == capture_id), None)
                if capture is not None:
                    # Başarısız analizler de zaman damgası alır; böylece aynı
                    # yakalama her istekte yeniden denenip kaynak tüketmez.
                    capture.probed_at = now()
                self._probe_pending.discard(capture_id)
                self._save_locked()

    def download_capture(self, capture_id: str) -> tuple[DownloadTask, bool]:
        with self.lock:
            capture = next((item for item in self.captures if item.id == capture_id), None)
            if capture is None:
                raise ValueError("Yakalanan video bulunamadı.")
            if capture.drm:
                # DRM korumalı içerik indirilemez; korumayı aşmaya çalışmıyoruz.
                raise ValueError(t("error.drm"))

        # Eşleştirme yt-dlp probe'u çalıştırabilir; kilit dışında yapılır.
        anchor, audio_url = self._pair_capture(capture)

        with self.lock:
            # Kilit dışında yakalama kaldırılmış olabilir.
            if not any(item.id == capture.id for item in self.captures):
                raise ValueError("Yakalanan video bulunamadı.")
            for existing in self.tasks.values():
                if existing.url == anchor.url and existing.status not in {"completed", "canceled"}:
                    return existing, True
            task = self._add_task_locked(
                anchor.url,
                kind=anchor.kind,
                title=(
                    capture.title
                    or capture.page_title
                    or anchor.title
                    or anchor.page_title
                ),
                page_url=capture.page_url or anchor.page_url,
                referer=(
                    capture.referer
                    or capture.page_url
                    or anchor.referer
                    or anchor.page_url
                ),
            )
            task.audio_url = audio_url
            remove_ids = {capture.id, anchor.id}
            if audio_url:
                # Eşleştirilen ses yakalaması da listeden düşsün; aynı akış
                # ikinci kez tek başına kuyruğa eklenmesin.
                remove_ids.update(
                    item.id for item in self.captures if item.url == audio_url
                )
            self.captures = [
                item for item in self.captures if item.id not in remove_ids
            ]
            self._save_locked()
            self._wake.set()
            if audio_url:
                log.info(
                    "Yakalama ses+görüntü olarak eşleştirildi: %s + %s",
                    redact_url(anchor.url, 120),
                    redact_url(audio_url, 120),
                )
            return task, False

    def download_all_captures(self) -> tuple[int, int]:
        """Listedeki tüm yakalananları kuyruğa ekler.

        Aynı sayfadaki ses-only ve görüntü-only akışlar tek görevde
        birleştirilir; eşleştirilen yakalamalar ikinci kez kuyruğa eklenmez.
        Dönen değer: (eklenen, zaten kuyrukta olan) sayısı.
        """
        with self.lock:
            capture_ids = [capture.id for capture in self.captures]
        added = duplicates = 0
        for capture_id in capture_ids:
            with self.lock:
                still_present = any(
                    capture.id == capture_id for capture in self.captures
                )
            if not still_present:
                continue
            try:
                _, duplicate = self.download_capture(capture_id)
            except Exception:
                log.exception("Yakalanan video kuyruğa eklenemedi: %s", capture_id)
                continue
            if duplicate:
                duplicates += 1
            else:
                added += 1
        return added, duplicates

    def remove_capture(self, capture_id: str) -> None:
        with self.lock:
            self._snapshot_cache = None
            self.captures = [item for item in self.captures if item.id != capture_id]
            self._save_locked()

    def clear_captures(self) -> None:
        with self.lock:
            self._snapshot_cache = None
            self.captures = []
            self._save_locked()

    def pause_task(self, task_id: str) -> None:
        with self.lock:
            self._snapshot_cache = None
            task = self.tasks.get(task_id)
            if task is None:
                return
            if task.status == "queued":
                task.status = "paused"
                task.auto_resume = False
                task.detail = t("task.status.paused")
                task.updated_at = now()
            elif task.status in ACTIVE_STATUSES:
                task.status = "pausing"
                task.detail = t("task.status.pausing")
                task.auto_resume = False
                self.pause_requested.add(task_id)
                controller = self.controllers.get(task_id)
                if controller is not None:
                    controller.pause()
            else:
                return
            self._save_locked()
            self._wake.set()

    def resume_task(self, task_id: str) -> None:
        with self.lock:
            self._snapshot_cache = None
            task = self.tasks.get(task_id)
            if task is None or task.status not in {"paused", "error", "canceled"}:
                return
            task.status = "queued"
            task.error = ""
            task.speed = 0.0
            task.eta = 0
            task.retry_count = 0
            task.available_at = 0.0
            task.auto_resume = True
            task.detail = t("task.status.queued")
            task.updated_at = now()
            self.pause_requested.discard(task_id)
            self.cancel_requested.discard(task_id)
            self._finish_action_done = False
            self._save_locked()
            self._wake.set()

    def cancel_task(self, task_id: str) -> None:
        with self.lock:
            self._snapshot_cache = None
            task = self.tasks.get(task_id)
            if task is None:
                return
            if task.status in {"queued", "paused", "error"}:
                task.status = "canceled"
                task.speed = 0.0
                task.eta = 0
                task.detail = t("task.status.canceled")
                task.auto_resume = False
                task.updated_at = now()
                self._cleanup_parts(task_id)
            elif task.status in ACTIVE_STATUSES:
                task.status = "canceling"
                task.detail = t("task.status.canceling")
                task.auto_resume = False
                self.cancel_requested.add(task_id)
                controller = self.controllers.get(task_id)
                if controller is not None:
                    controller.cancel()
            else:
                return
            self._save_locked()
            self._wake.set()

    def retry_task(self, task_id: str) -> None:
        with self.lock:
            self._snapshot_cache = None
            task = self.tasks.get(task_id)
            if task is None:
                return
            if task.status not in {"error", "canceled", "paused"}:
                return
            task.status = "queued"
            task.error = ""
            task.progress = 0.0
            task.speed = 0.0
            task.eta = 0
            task.downloaded = 0
            task.total = 0
            task.retry_count = 0
            task.available_at = 0.0
            task.detail = t("task.status.queued")
            task.auto_resume = True
            task.updated_at = now()
            self.pause_requested.discard(task_id)
            self.cancel_requested.discard(task_id)
            self._finish_action_done = False
            self._save_locked()
            self._wake.set()

    def remove_task(self, task_id: str) -> bool:
        with self.lock:
            self._snapshot_cache = None
            task = self.tasks.get(task_id)
            if task is None:
                return False
            if task.status in ACTIVE_STATUSES:
                return False
            self.tasks.pop(task_id, None)
            self._cleanup_parts(task_id)
            self._save_locked()
            return True

    def clear_completed(self) -> None:
        with self.lock:
            self._snapshot_cache = None
            self.tasks = {
                task_id: task
                for task_id, task in self.tasks.items()
                if task.status != "completed"
            }
            self._save_locked()

    def clear_finished(self) -> None:
        with self.lock:
            self._snapshot_cache = None
            keep: dict[str, DownloadTask] = {}
            for task_id, task in self.tasks.items():
                if task.status in FINISHED_STATUSES:
                    if task.status in {"canceled", "error"}:
                        self._cleanup_parts(task_id)
                    continue
                keep[task_id] = task
            self.tasks = keep
            self._save_locked()

    def set_priority(self, task_id: str, priority: str) -> bool:
        """Görevin önceliğini ayarlar (low/normal/high)."""
        value = str(priority or "").strip().lower()
        if value not in PRIORITY_VALUES:
            return False
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None:
                return False
            task.priority = value
            task.updated_at = now()
            self._snapshot_cache = None
            self._save_locked(throttle=True)
            self._wake.set()
            return True

    def move_task(self, task_id: str, direction: int) -> bool:
        """Görevi kuyrukta yukarı (-1) veya aşağı (+1) taşır.

        Yalnızca sıradaki (queued) görevler taşınabilir. Başarıda True döner.
        """
        with self.lock:
            if task_id not in self.tasks:
                return False
            task = self.tasks[task_id]
            if task.status != "queued":
                return False
            ids = list(self.tasks.keys())
            idx = ids.index(task_id)
            new_idx = idx + (1 if direction > 0 else -1)
            if new_idx < 0 or new_idx >= len(ids):
                return False
            if self.tasks[ids[new_idx]].status != "queued":
                return False
            ordered = [(k, v) for k, v in self.tasks.items()]
            ordered[idx], ordered[new_idx] = ordered[new_idx], ordered[idx]
            self.tasks = {k: v for k, v in ordered}
            self._snapshot_cache = None
            self._save_locked(throttle=True)
            return True

    def sort_queue(self, key: str = "created") -> int:
        """Kuyruktaki sıradaki görevleri belirtilen anahtara göre sıralar.

        key: created | size | title. Döner: etkilenen görev sayısı.
        """
        with self.lock:
            queued_ids = [tid for tid, tsk in self.tasks.items() if tsk.status == "queued"]
            if len(queued_ids) < 2:
                return 0

            def sort_key(tid):
                tsk = self.tasks[tid]
                if key == "size":
                    return (tsk.total or 0,)
                if key == "title":
                    return (tsk.display_title().lower(),)
                if key == "priority":
                    return (-PRIORITY_RANK.get(str(tsk.priority or "normal"), 1), tsk.created_at)
                return (tsk.created_at,)

            ordered_queued = sorted(queued_ids, key=sort_key)
            new_order: list[str] = []
            q_iter = iter(ordered_queued)
            for tid in self.tasks.keys():
                if self.tasks[tid].status == "queued":
                    new_order.append(next(q_iter))
                else:
                    new_order.append(tid)
            self.tasks = {tid: self.tasks[tid] for tid in new_order}
            self._snapshot_cache = None
            self._save_locked(throttle=True)
            return len(queued_ids)

    def clear_queue(self) -> int:
        """Tüm indirme görevlerini (aktif olanlar dahil) listeden kaldırır.

        Aktif görevlerin iş parçacıkları kendi ``finally`` bloklarında
        temizlenene kadar ``active_ids`` korunur. Böylece yeni kuyruk
        temizlendikten hemen sonra eşzamanlılık sınırı aşılmaz.
        """
        with self.lock:
            active_ids = {
                tid for tid, task in self.tasks.items() if task.status in ACTIVE_STATUSES
            }
            for task_id in active_ids:
                self.cancel_requested.add(task_id)
                controller = self.controllers.get(task_id)
                if controller is not None:
                    try:
                        controller.cancel()
                    except Exception:
                        pass
            removed = len(self.tasks)
            for task_id, task in self.tasks.items():
                if task_id not in active_ids:
                    self._cleanup_parts(task_id)
            self.tasks.clear()
            # aktif_ids/controllers/cancel_requested bilinçli olarak bırakılır:
            # çalışan görevlerin iş parçacıkları bunları kendileri temizler.
            self.pause_requested = {
                task_id for task_id in self.pause_requested if task_id in active_ids
            }
            self.cancel_requested = {
                task_id for task_id in self.cancel_requested if task_id in active_ids
            }
            self.controllers = {
                task_id: controller
                for task_id, controller in self.controllers.items()
                if task_id in active_ids
            }
            self._finish_action_done = False
            self._save_locked()
            self._wake.set()
        return removed

    def pause_all(self) -> None:
        with self.lock:
            ids = [task.id for task in self.tasks.values() if task.status in ACTIVE_STATUSES or task.status == "queued"]
        for task_id in ids:
            self.pause_task(task_id)

    def resume_all(self) -> None:
        with self.lock:
            ids = [task.id for task in self.tasks.values() if task.status in {"paused", "error", "canceled"}]
        for task_id in ids:
            self.resume_task(task_id)

    def retry_failed(self) -> int:
        """Hatalı görevleri yeniden kuyruğa alır ve sayısını döner."""
        with self.lock:
            ids = [task.id for task in self.tasks.values() if task.status == "error"]
        for task_id in ids:
            self.retry_task(task_id)
        return len(ids)

    def _cleanup_parts(self, task_id: str) -> None:
        shutil.rmtree(PARTS_DIR / task_id, ignore_errors=True)

    def _record_speed_stat(self, speed: float) -> None:
        store = getattr(self, "stats_store", None)
        if store is None:
            return
        try:
            store.record_speed(speed)
        except Exception:
            pass

    def _record_completed_stat(self, size: int) -> None:
        store = getattr(self, "stats_store", None)
        if store is None:
            return
        try:
            store.record_completed(max(0, int(size or 0)))
        except Exception:
            log.exception("Tamamlanma istatistiği yazılamadı")

    def _record_error_stat(self) -> None:
        store = getattr(self, "stats_store", None)
        if store is None:
            return
        try:
            store.record_error()
        except Exception:
            log.exception("Hata istatistiği yazılamadı")

    def _organize_download(self, path: str) -> str:
        """Ayar açıksa tamamlanan dosyayı türüne göre alt klasöre taşır."""
        if not path:
            return path
        try:
            if not bool(self.config.get("organize_by_type", False)):
                return path
        except Exception:
            return path
        try:
            source = Path(path)
            if not source.is_file():
                return path
            root = Path(self.config.download_dir).resolve()
            resolved = source.resolve()
            # Yalnızca indirme klasörünün doğrudan içindeki dosyaları taşı;
            # kullanıcının kendi alt klasör yapısına dokunma.
            if resolved.parent != root:
                return path
            category = media_category(source.name)
            target_dir = root / category
            if resolved.parent == target_dir.resolve():
                return path
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / source.name
            if target.exists():
                target = unique_path(target_dir, source.name)
            shutil.move(str(source), str(target))
            sidecar = Path(str(source) + ".sha256")
            if sidecar.is_file():
                try:
                    shutil.move(str(sidecar), str(target) + ".sha256")
                except OSError:
                    pass
            log.info("Dosya türüne göre taşındı: %s -> %s", source.name, target)
            return str(target)
        except Exception:
            log.exception("Dosya türüne göre klasörleme başarısız: %s", path)
            return path

    def _maybe_auto_retry_locked(self, task: DownloadTask, error: object) -> bool:
        """Geçici hatada görevi geri çekilme süresiyle yeniden kuyruğa alır.

        Kalıcı hatalar (DRM, 404, özel video vb.) yeniden denenmez. Dönüş
        değeri görevin otomatik yeniden denemeye alınıp alınmadığını belirtir.
        """
        if not bool(self.config.get("auto_retry", True)):
            return False
        try:
            limit = max(0, min(5, int(self.config.get("auto_retry_limit", 2) or 0)))
        except (TypeError, ValueError):
            limit = 2
        if limit <= 0 or task.retry_count >= limit:
            return False
        message = str(error or "")
        if not is_transient_error(error):
            return False

        task.retry_count += 1
        safe_message = redact_text(message)
        retry_after = float(getattr(error, "retry_after", 0.0) or 0.0)
        delay = max(
            auto_retry_delay(task.retry_count),
            min(AUTO_RETRY_RETRY_AFTER_CAP, int(retry_after)),
        )
        task.status = "queued"
        task.available_at = time.time() + delay
        task.error = safe_message
        task.speed = 0.0
        task.eta = 0
        task.detail = t(
            "task.detail.auto_retry",
            count=task.retry_count,
            limit=limit,
            seconds=delay,
        )
        task.auto_resume = True
        task.updated_at = now()
        self._finish_action_done = False
        log.warning(
            "Görev geçici hatayla durdu, %s sn sonra yeniden denenecek "
            "(%s/%s): %s",
            delay,
            task.retry_count,
            limit,
            safe_message,
        )
        return True

    # ------------------------------------------------------------------ scheduler
    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            try:
                started = False
                with self.lock:
                    if not self._shutting_down:
                        max_concurrent = int(self.config.get("max_concurrent", 2) or 2)
                        if len(self.active_ids) < max_concurrent:
                            current = time.time()
                            candidates = [
                                (index, task)
                                for index, task in enumerate(self.tasks.values())
                                if task.status == "queued"
                                and task.id not in self.active_ids
                                and float(task.available_at or 0.0) <= current
                            ]
                            # Öncelik: yüksek > normal > düşük; eşitlikte kuyruk sırası.
                            candidates.sort(
                                key=lambda item: (
                                    -PRIORITY_RANK.get(str(item[1].priority or "normal"), 1),
                                    item[0],
                                )
                            )
                            task = candidates[0][1] if candidates else None
                            if task is not None:
                                task.available_at = 0.0
                                task.status = "starting"
                                task.detail = t("task.status.starting")
                                task.updated_at = now()
                                self.active_ids.add(task.id)
                                thread = threading.Thread(
                                    target=self._run_task,
                                    args=(task.id,),
                                    name=f"videoavci-task-{task.id}",
                                    daemon=True,
                                )
                                self.threads[task.id] = thread
                                thread.start()
                                started = True
                    if started:
                        self._save_locked()
            except Exception:
                log.exception("Zamanlayıcı hatası")
            self._wake.wait(0.35)
            self._wake.clear()

    # ------------------------------------------------------------------ run task
    def _mode_for(self, task: DownloadTask) -> str:
        if str(self.config.get("cookies_browser", "none")) != "none":
            return "ytdlp"
        if cookies_file_path(self.config.get("cookies_file", "")):
            return "ytdlp"
        if is_youtube_url(task.url):
            return "ytdlp"
        if task.kind in {"hls", "dash", "page"}:
            return "ytdlp"
        if task.kind == "direct":
            return "direct"
        if is_manifest_url(task.url):
            return "ytdlp"
        # Bilinmeyen uzantılar için önce doğrudan indirmeyi dene; HTML dönerse
        # _run_task içinde yt-dlp'ye otomatik geçilir.
        return "direct"

    def _progress_callback(self, task_id: str):
        def callback(downloaded: int, total: int, percent: float, speed: float, eta: int) -> None:
            with self.lock:
                task = self.tasks.get(task_id)
                if task is None:
                    return
                task.downloaded = max(0, int(downloaded or 0))
                if total:
                    task.total = int(total)
                task.progress = max(0.0, min(100.0, float(percent or 0)))
                task.speed = max(0.0, float(speed or 0))
                task.eta = max(0, int(eta or 0))
                task.updated_at = now()
                self._record_speed_stat(task.speed)
                self._save_locked(throttle=True)

        return callback

    def _status_callback(self, task_id: str):
        def callback(status: str, text: str = "") -> None:
            with self.lock:
                task = self.tasks.get(task_id)
                if task is None:
                    return
                if text:
                    task.detail = text
                if status in {"starting", "analyzing", "downloading", "processing"}:
                    if task.status not in {"pausing", "canceling"}:
                        task.status = status
                task.updated_at = now()

        return callback

    def _title_callback(self, task_id: str):
        def callback(title: str, filename: str, total: int) -> None:
            with self.lock:
                task = self.tasks.get(task_id)
                if task is None:
                    return
                if title:
                    task.title = title
                if filename:
                    task.format_note = filename
                if total:
                    task.total = int(total)
                task.updated_at = now()

        return callback

    def _metadata_callback(self, task_id: str):
        def callback(metadata: dict) -> None:
            with self.lock:
                task = self.tasks.get(task_id)
                if task is None:
                    return
                if metadata.get("title"):
                    task.title = str(metadata["title"])
                task.duration = int(metadata.get("duration") or 0)
                task.thumbnail = str(metadata.get("thumbnail") or "")
                task.extractor = str(metadata.get("extractor") or "")
                task.analyzed = True
                if metadata.get("format_note"):
                    task.format_note = str(metadata["format_note"])
                task.updated_at = now()

        return callback

    def _log_callback(self, task_id: str):
        def callback(line: str) -> None:
            with self.lock:
                task = self.tasks.get(task_id)
                if task is None:
                    return
                safe_line = redact_text(str(line).strip(), 2000)
                text = (task.log_tail or "") + safe_line + "\n"
                task.log_tail = text[-8000:]

        return callback

    def _probe_av(self, url: str, referer: str = "") -> tuple[bool, bool]:
        """URL'nin ses ve görüntü içerip içermediğini yt-dlp ile hızlıca sınar."""
        try:
            self._validate_network_target(url)
        except PermanentDownloadError:
            return False, False
        cmd = ytdlp_base_command() + [
            "--no-playlist",
            "--no-warnings",
            "--dump-single-json",
            "--socket-timeout",
            "20",
            "--user-agent",
            USER_AGENT,
        ]
        cmd += youtube_extra_args(url, config=getattr(self, "config", None))
        cmd += ssl_verify_args(getattr(self, "config", None))
        try:
            with secure_header_config(
                {"Referer": referer} if referer else None
            ) as header_args:
                with self._probe_guard_proxy() as guard:
                    cmd += header_args
                    cmd += ["--proxy", guard.url, url]
                    result = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=45,
                        env=safe_subprocess_env(),
                    )
        except Exception:
            return False, False
        if result.returncode != 0 or not result.stdout.strip():
            return False, False
        info: dict[str, Any] | None = None
        for line in reversed(result.stdout.strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                info = parsed
                break
        if info is None:
            return False, False

        formats = [fmt for fmt in (info.get("formats") or [info]) if isinstance(fmt, dict)]
        if not formats:
            formats = [info]
        audio = False
        video = False
        for fmt in formats:
            if str(fmt.get("acodec") or "").lower() not in ("", "none"):
                audio = True
            if str(fmt.get("vcodec") or "").lower() not in ("", "none"):
                video = True
            if str(fmt.get("audio_ext") or "").lower() not in ("", "none"):
                audio = True
            if str(fmt.get("video_ext") or "").lower() not in ("", "none"):
                video = True
        return audio, video

    @staticmethod
    def _needs_av_merge(task: "DownloadTask") -> bool:
        """Görev için ayrı ses akışı indirip birleştirmek gerekiyor mu?

        Kullanıcı "sadece ses" kalitesini seçtiyse yt-dlp zaten MP3 üretir;
        ayrıca ses akışı indirmek ve birleştirmeye çalışmak gereksizdir.
        """
        return (
            task.kind in {"hls", "dash"}
            and task.quality != "audio"
            and not task.audio_url
        )

    @staticmethod
    def _capture_role(capture: "Capture | None") -> str:
        """Yakalamanın akış rolünü döndürür: ``audio``, ``video``, ``av`` veya ``""``.

        HLS/DASH medya listeleri ayrı ses ve görüntü akışlarıdır. Bu akışların
        yt-dlp biçim bilgisi çoğu zaman güvenilir değildir (her ikisi de
        ``video_ext=mp4`` görünebilir); bu yüzden uygulamanın kendi probe
        etiketleri birincil kaynak olarak kullanılır.
        """
        if capture is None:
            return ""
        # Sayfa yakalamaları tam video sayfasıdır; ses/görüntü parçası değildir.
        if str(getattr(capture, "kind", "") or "").strip().lower() == "page":
            return ""
        media_kind = str(getattr(capture, "media_kind", "") or "").strip().lower()
        if media_kind in {"audio", "video", "av"}:
            return media_kind
        info = str(getattr(capture, "media_info", "") or "").strip().lower()
        if "sessiz" in info:
            return "video"
        if "sesli" in info:
            # "1080p · sesli" birleşik akıştır; yalnızca "sesli" ses-only'dir.
            if re.search(r"\d{3,4}\s*p", info):
                return "av"
            return "audio"
        if info in {"ses", "sadece ses"}:
            return "audio"
        content_type = str(getattr(capture, "content_type", "") or "").strip().lower()
        if content_type.startswith("audio/"):
            return "audio"
        if content_type.startswith("video/"):
            return "video"
        extension = url_extension(str(getattr(capture, "url", "") or ""))
        if extension in AUDIO_EXTENSIONS:
            return "audio"
        if extension in MEDIA_EXTENSIONS:
            return "video"
        return ""

    @staticmethod
    def _normalize_capture_role_label(capture: "Capture") -> None:
        """Eski ``manifest`` etiketlerini ses/görüntü rolüne dönüştürür.

        Önceki sürümlerde ses-only HLS akışları ``manifest`` + ``sesli``,
        görüntü-only akışlar ``manifest`` + ``... · sessiz`` olarak
        kaydediliyordu. Bunları yeni etiketlere taşı ki kullanıcı listeyi
        yeniden probe beklemeden doğru görsün.
        """
        if str(getattr(capture, "media_kind", "") or "") != "manifest":
            return
        role = DownloadManager._capture_role(capture)
        if role not in {"audio", "video", "av"}:
            return
        capture.media_kind = role
        if role == "av":
            info = str(getattr(capture, "media_info", "") or "")
            capture.media_info = re.sub(
                r"\s*·\s*sesli\s*$",
                "",
                info,
                flags=re.IGNORECASE,
            ).strip()

    @staticmethod
    def _page_key(url: str) -> str:
        """Sayfa adresini sorgu dizesiyle birlikte karşılaştırılabilir hâle getirir."""
        try:
            parts = urlsplit(str(url or "").strip())
        except ValueError:
            return ""
        if not parts.netloc:
            return ""
        host = parts.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = parts.path.rstrip("/") or "/"
        return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")

    @classmethod
    def _same_page(cls, first: str, second: str) -> bool:
        """İki adresin aynı video sayfasına ait olup olmadığını söyler."""
        first = str(first or "").strip()
        second = str(second or "").strip()
        if not first or not second:
            return False
        if first == second:
            return True
        key = cls._page_key(first)
        return bool(key) and key == cls._page_key(second)

    def _find_stream_capture(
        self,
        page_url: str,
        exclude_url: str,
        role: str,
        *,
        probe: bool = True,
        probe_limit: int = 3,
    ) -> "Capture | None":
        """Aynı sayfadaki istenen roldeki (ses/görüntü) akışı bulur.

        Önce uygulamanın kendi probe etiketleri kullanılır; etiketi bilinmeyen
        adaylar için yalnızca sınırlı sayıda yt-dlp probe'u çalıştırılır.
        """
        if role not in {"audio", "video"}:
            return None
        page_url = str(page_url or "").strip()
        if not page_url:
            return None
        with self.lock:
            candidates = [
                capture
                for capture in self.captures
                if capture.url != exclude_url
                and getattr(capture, "kind", "") in {"hls", "dash", "direct"}
                and not getattr(capture, "drm", False)
                and DownloadManager._same_page(
                    str(getattr(capture, "page_url", "") or ""),
                    page_url,
                )
            ]
        unknown: list[Capture] = []
        for capture in candidates:
            capture_role = DownloadManager._capture_role(capture)
            if capture_role == role:
                return capture
            if capture_role in {"", "manifest"}:
                unknown.append(capture)
        if not probe:
            return None
        for capture in unknown[: max(0, int(probe_limit))]:
            audio, video = self._probe_av(
                capture.url,
                page_url or str(getattr(capture, "page_url", "") or ""),
            )
            if role == "audio" and audio and not video:
                return capture
            if role == "video" and video and not audio:
                return capture
        return None

    def _find_matching_audio(self, task: "DownloadTask") -> str:
        """Aynı sayfadaki ses-only yakalamayı bulur; yoksa boş dize döner."""
        capture = DownloadManager._find_stream_capture(
            self,
            str(getattr(task, "page_url", "") or ""),
            str(getattr(task, "url", "") or ""),
            "audio",
            probe=True,
        )
        return capture.url if capture is not None else ""

    def _find_matching_video(self, task: "DownloadTask") -> str:
        """Aynı sayfadaki görüntü-only yakalamayı bulur; yoksa boş dize döner."""
        capture = DownloadManager._find_stream_capture(
            self,
            str(getattr(task, "page_url", "") or ""),
            str(getattr(task, "url", "") or ""),
            "video",
            probe=True,
        )
        return capture.url if capture is not None else ""

    def _find_combined_stream(self, task: "DownloadTask", probe: bool = False) -> str:
        """Ses-only akış bulunamazsa aynı sayfadaki sesli/birleşik akışı döner.

        ``probe`` yalnızca birleştirme başarısız olduğunda kullanılır; bu
        durumda medya etiketi güvenilir değilse adayların gerçekten iki akış
        içerdiği yt-dlp ile sınırlı sayıda denenir.
        """
        page_url = str(getattr(task, "page_url", "") or "").strip()
        if not page_url:
            return ""
        with self.lock:
            candidates = [
                capture
                for capture in self.captures
                if getattr(capture, "kind", "") in {"hls", "dash", "direct"}
                and not getattr(capture, "drm", False)
                and capture.url != task.url
                and DownloadManager._same_page(
                    str(getattr(capture, "page_url", "") or ""),
                    page_url,
                )
            ]
        unknown: list[Capture] = []
        for capture in candidates:
            capture_role = DownloadManager._capture_role(capture)
            if capture_role == "av":
                return capture.url
            if capture_role in {"", "manifest"}:
                unknown.append(capture)
        if probe:
            for capture in unknown[:3]:
                audio, video = self._probe_av(
                    capture.url,
                    page_url or str(getattr(capture, "page_url", "") or ""),
                )
                if audio and video:
                    return capture.url
        return ""

    def _pair_capture(self, capture: "Capture") -> tuple["Capture", str]:
        """Seçilen yakalamayı aynı sayfadaki tamamlayıcı akışla eşleştirir.

        Dönen ilk değer indirilecek ana (mümkünse görüntü) yakalama, ikinci
        değer ise ffmpeg ile birleştirilecek ses akışı URL'sidir. Eşleşme
        yoksa yakalamanın kendisi ve boş dize döner.
        """
        page_url = str(
            getattr(capture, "page_url", "")
            or getattr(capture, "referer", "")
            or ""
        ).strip()
        role = DownloadManager._capture_role(capture)
        if role == "audio":
            video = DownloadManager._find_stream_capture(
                self,
                page_url,
                capture.url,
                "video",
                probe=True,
            )
            if video is not None:
                return video, capture.url
        elif role == "video":
            audio = DownloadManager._find_stream_capture(
                self,
                page_url,
                capture.url,
                "audio",
                probe=True,
            )
            if audio is not None:
                return capture, audio.url
        return capture, ""

    def _prepare_av_pair(self, task: "DownloadTask") -> None:
        """Görev URL'sine göre ses/görüntü akışlarını iki yönlü eşleştirir.

        Kullanıcı ister ses-only ister görüntü-only yakalamayı seçsin, aynı
        sayfada tamamlayıcı akış varsa görev tek dosyada birleştirilir.
        """
        if str(task.quality or "best") == "audio":
            return
        page_url = str(getattr(task, "page_url", "") or "").strip()
        if not page_url:
            return
        capture = None
        with self.lock:
            for item in self.captures:
                if item.url == task.url:
                    capture = item
                    break
        role = DownloadManager._capture_role(capture) if capture is not None else ""

        if role == "audio":
            video = DownloadManager._find_stream_capture(
                self,
                page_url,
                task.url,
                "video",
                probe=True,
            )
            if video is not None:
                task.audio_url = task.url
                task.url = video.url
                if str(getattr(video, "kind", "") or ""):
                    task.kind = video.kind
                log.info(
                    "Ses akışı görüntü akışıyla eşleştirildi: %s + %s",
                    redact_url(video.url, 120),
                    redact_url(task.audio_url, 120),
                )
                return
            combined = DownloadManager._find_combined_stream(self, task, probe=True)
            if combined and combined != task.url:
                task.url = combined
                task.audio_url = ""
                log.info(
                    "Ses akışı yerine sesli birleşik akışa geçildi: %s",
                    redact_url(combined, 160),
                )
            return

        if role == "video":
            audio = DownloadManager._find_stream_capture(
                self,
                page_url,
                task.url,
                "audio",
                probe=True,
            )
            if audio is not None:
                task.audio_url = audio.url
                log.info(
                    "Görüntü akışı ses akışıyla eşleştirildi: %s + %s",
                    redact_url(task.url, 120),
                    redact_url(audio.url, 120),
                )
                return
            combined = DownloadManager._find_combined_stream(self, task, probe=True)
            if combined and combined != task.url:
                task.url = combined
                task.audio_url = ""
                log.info(
                    "Sessiz akış yerine sesli birleşik akışa geçildi: %s",
                    redact_url(combined, 160),
                )
            return

        if role == "av":
            return

        # Rol bilinmiyorsa eski davranış: HLS/DASH için ses akışı ara.
        if task.kind in {"hls", "dash"}:
            audio = DownloadManager._find_matching_audio(self, task)
            if audio:
                task.audio_url = audio
                log.info(
                    "Eşleşen ses akışı bulundu: %s", redact_url(audio, 160)
                )
                return
            combined = DownloadManager._find_combined_stream(self, task)
            if combined and combined != task.url:
                task.url = combined
                task.audio_url = ""
                log.info(
                    "Sesli birleşik akışa geçildi: %s",
                    redact_url(combined, 160),
                )

    def _download_one(
        self,
        task: "DownloadTask",
        url: str,
        task_id: str,
        audio_only: bool = False,
        video_only: bool = False,
    ) -> str:
        self._validate_network_target(url)
        orig_url = task.url
        task.url = url
        downloader = YtDlpDownloader(
            task,
            self.config,
            self._progress_callback(task_id),
            self._status_callback(task_id),
            self._log_callback(task_id),
            self._metadata_callback(task_id),
            audio_only=audio_only,
            video_only=video_only,
        )
        try:
            with self.lock:
                self.controllers[task_id] = downloader
                if task_id in self.pause_requested:
                    downloader.pause()
                if task_id in self.cancel_requested:
                    downloader.cancel()
            return downloader.run()
        finally:
            # Hata olsa da URL'yi orijinaline geri yükle.
            task.url = orig_url

    def _validate_final_media(self, task: DownloadTask, path: str) -> None:
        """Tamamlanan dosyada beklenen ses/görüntü akışlarını doğrular.

        Varsayılan olarak video indirmelerinde iki akış da beklenir; böylece
        "sesi olmayan video" veya "görüntüsü olmayan ses" dosyası sessizce
        başarılı görünmez. ``allow_silent_video`` açıksa görüntüsü olan
        sessiz videolar kabul edilir. Doğrudan ses dosyaları (ör. MP3) için
        her zaman yalnızca ses akışı yeterlidir.
        """
        streams = self._probe_file_streams(path)
        if streams is None:
            # ffprobe yoksa indirmeyi engelleme; kullanıcıyı bilgilendir.
            self._log_callback(task.id)(
                "Uyarı: ffprobe bulunamadığı için ses/görüntü doğrulanamadı."
            )
            return
        has_video, has_audio = streams
        quality = str(task.quality or "best")
        if quality == "audio":
            if not has_audio:
                raise PermanentDownloadError(
                    "İndirilen dosyada ses akışı bulunamadı; dosya tamamlanmış sayılmadı.",
                    code="missing_audio",
                )
            return
        accept_silent = self._allow_silent_video()
        if str(task.kind or "") in {"page", "hls", "dash"}:
            missing = []
            if not has_video:
                missing.append("görüntü")
            if not has_audio and not accept_silent:
                missing.append("ses")
            if missing:
                hint = ""
                if not has_video:
                    hint = (
                        " Aynı sayfada eşleşen görüntü akışı bulunamadı; "
                        "sayfa bağlantısını (SAYFA) indirmeyi deneyin."
                    )
                elif not has_audio:
                    hint = (
                        " Aynı sayfada eşleşen ses akışı bulunamadı; "
                        "sayfa bağlantısını (SAYFA) indirmeyi deneyin."
                    )
                raise PermanentDownloadError(
                    "İndirilen dosyada "
                    + " ve ".join(missing)
                    + " akışı yok; eksik dosya tamamlanmış sayılmadı."
                    + hint,
                    code="missing_stream",
                )
            if has_video and not has_audio:
                self._log_callback(task.id)(
                    "Sessiz video kabul edildi (allow_silent_video açık)."
                )
            return
        # Doğrudan bağlantı: video varsa sesi de olmalı. Yalnızca ses içeren
        # dosyalar (MP3/M4A vb.) geçerli kabul edilir.
        if has_video and not has_audio:
            if not accept_silent:
                raise PermanentDownloadError(
                    "İndirilen videoda ses akışı yok; dosya tamamlanmış sayılmadı.",
                    code="missing_audio",
                )
            self._log_callback(task.id)(
                "Sessiz video kabul edildi (allow_silent_video açık)."
            )
        if not has_video and not has_audio:
            raise PermanentDownloadError(
                "İndirilen dosyada ses veya görüntü akışı bulunamadı.",
                code="missing_media",
            )

    def _merge_av(self, video_path: str, audio_path: str) -> str:
        """Video ve ses dosyalarını ffmpeg ile tek dosyada birleştirir.

        Metadata temizlenir; böylece site bağlantıları/etiketleri dosyaya
        yapışmaz. Önce MP4, olmazsa MKV kabı denenir. Birleştirme başarısız
        olursa kaynak dosyalar silinmez ve hata yukarı iletilir.
        """
        video_p = Path(video_path)
        audio_p = Path(audio_path)
        if not video_p.is_file() or not audio_p.is_file():
            raise FileNotFoundError("Birleştirilecek video veya ses dosyası bulunamadı.")

        ffmpeg_bin = find_ffmpeg()
        if not ffmpeg_bin:
            raise FileNotFoundError(
                "ffmpeg bulunamadı. Video ve ses birleştirme için ffmpeg gerekli. "
                "Kurulum betiğini çalıştırın: ./install.sh --prepare"
            )

        errors: list[str] = []
        for suffix in (".mp4", ".mkv"):
            target = unique_path(video_p.parent, f"{video_p.stem}_merged{suffix}")
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_p),
                "-i",
                str(audio_p),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-map_metadata",
                "-1",
                "-c",
                "copy",
                str(target),
            ]
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(str(exc))
                continue
            if result.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                for source in (video_p, audio_p):
                    try:
                        source.unlink(missing_ok=True)
                    except OSError:
                        pass
                return str(target)
            errors.append((result.stderr or "").strip()[-500:])
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass

        detail = next((error for error in reversed(errors) if error), "bilinmeyen hata")
        raise RuntimeError(f"FFmpeg birleştirme başarısız: {detail}")

    @staticmethod
    def _discard_paths(paths: list[str] | tuple[str, ...]) -> None:
        """Başarısız denemeden kalan geçici/eksik dosyaları siler."""
        for item in paths or ():
            if not item:
                continue
            try:
                Path(item).unlink(missing_ok=True)
            except OSError:
                pass

    def _run_primary(self, task: DownloadTask, task_id: str, mode: str) -> str:
        """Birincil indirme yolunu (doğrudan, yt-dlp veya ayrı akış birleştirme) yürütür."""
        downloader = None
        produced: list[str] = []
        if task.audio_url:
            # Birleştirilmiş indirme: önce video, sonra ses, sonra ffmpeg merge.
            # video_only seçicisi, sesi olmayan akışlarda yt-dlp'nin
            # "format bulunamadı" hatasına düşmesini engeller.
            try:
                video_path = self._download_one(
                    task,
                    task.url,
                    task_id,
                    video_only=True,
                )
                produced.append(video_path)
                audio_path = self._download_one(
                    task,
                    task.audio_url,
                    task_id,
                    audio_only=True,
                )
                produced.append(audio_path)
            except BaseException:
                # İkinci akış indirilemezse tamamlanmış ilk dosyayı da sil;
                # aksi hâlde indirme klasöründe sahipsiz yarım çift kalır.
                self._discard_paths(produced)
                raise
            try:
                path = self._merge_av(video_path, audio_path)
                task.audio_url = ""  # tekrar birleştirme yapma
            except Exception as exc:
                if not os.path.isfile(video_path):
                    self._discard_paths(produced)
                    raise
                log.warning("Ses/video birleştirilemedi: %s", exc)
                self._log_callback(task_id)(f"Birleştirme hatası: {exc}")
                # Video-only dosyayı başarılı sayma. Aynı sayfada sesli
                # birleşik bir akış varsa onu dene; yoksa görevi hata yap.
                try:
                    combined_url = self._find_combined_stream(task, probe=True)
                except Exception:
                    combined_url = ""
                if combined_url and combined_url != task.url:
                    log.info(
                        "Birleştirme yerine sesli birleşik akış deneniyor: %s",
                        redact_url(combined_url, 160),
                    )
                    try:
                        path = self._download_one(task, combined_url, task_id)
                    except BaseException:
                        self._discard_paths([video_path, audio_path])
                        raise
                    self._discard_paths([video_path, audio_path])
                else:
                    task.audio_url = ""
                    self._log_callback(task_id)(
                        f"Birleştirilemeyen dosyalar: {video_path}, {audio_path}"
                    )
                    self._discard_paths([video_path, audio_path])
                    raise PermanentDownloadError(
                        "Ses ve görüntü birleştirilemedi; eksik dosya "
                        "tamamlanmış sayılmadı.",
                        code="merge_failed",
                    ) from exc
                task.audio_url = ""
            produced.append(path)
        else:
            if mode == "direct":
                downloader = DirectDownloader(
                    task,
                    self.config,
                    self._progress_callback(task_id),
                    self._status_callback(task_id),
                    self._title_callback(task_id),
                    self._log_callback(task_id),
                    shared_limiter=self.bandwidth_limiter,
                )
            else:
                downloader = YtDlpDownloader(
                    task,
                    self.config,
                    self._progress_callback(task_id),
                    self._status_callback(task_id),
                    self._log_callback(task_id),
                    self._metadata_callback(task_id),
                )

            with self.lock:
                self.controllers[task_id] = downloader
                if task_id in self.pause_requested:
                    downloader.pause()
                if task_id in self.cancel_requested:
                    downloader.cancel()

            try:
                path = downloader.run()
            except NotDirectError:
                if mode != "direct":
                    raise
                log.info("Doğrudan indirme başarısız, yt-dlp'ye geçiliyor: %s", task_id)
                with self.lock:
                    task.kind = "page"
                    task.detail = t("task.detail.trying_page")
                downloader = YtDlpDownloader(
                    task,
                    self.config,
                    self._progress_callback(task_id),
                    self._status_callback(task_id),
                    self._log_callback(task_id),
                    self._metadata_callback(task_id),
                )
                with self.lock:
                    self.controllers[task_id] = downloader
                    if task_id in self.pause_requested:
                        downloader.pause()
                    if task_id in self.cancel_requested:
                        downloader.cancel()
                path = downloader.run()
            produced.append(path)

        # Son güvenlik kontrolü: video indirmelerinde hem ses hem görüntü
        # akışı bulunmalı. Eksik dosya "tamamlandı" olarak işaretlenmez.
        try:
            self._validate_final_media(task, path)
        except BaseException:
            self._discard_paths(produced)
            raise
        return path

    def _validate_network_target(self, url: str) -> None:
        """İndirme hedefini SSRF'ye karşı denetler; engellenirse kalıcı hata verir."""
        if not url:
            return
        try:
            validate_url(url, allow_private=self._allow_local_network(), resolve=True)
        except BlockedUrlError as exc:
            raise PermanentDownloadError(str(exc), code="blocked_url") from exc

    def _should_try_fallback(self, error: BaseException, task_id: str) -> bool:
        """Hatanın ardından ffmpeg/sayfa tarama yedeğinin denenip denenmeyeceği."""
        if task_id in self.cancel_requested or task_id in self.pause_requested:
            return False
        if isinstance(error, (DrmProtectedError, DiskSpaceError, PermissionDeniedError)):
            return False
        code = str(getattr(error, "code", "") or "").lower()
        if code in {
            "drm",
            "disk_space",
            "permission",
            "permission_denied",
            "read_only",
            "blocked_url",
        }:
            return False
        text = str(error or "").lower()
        tokens = (
            "drm",
            "widevine",
            "playready",
            "fairplay",
            "sample-aes",
            "no space left",
            "disk full",
            "enospc",
            "read-only file system",
            "quota exceeded",
        )
        if any(token in text for token in tokens):
            return False
        return True

    def _check_fallback_stop(self, task_id: str) -> None:
        if task_id in self.cancel_requested:
            raise TaskCanceled()
        if task_id in self.pause_requested:
            raise TaskPaused()

    def _run_ffmpeg_candidate(
        self,
        task_id: str,
        task: DownloadTask,
        url: str,
        audio_url: str = "",
    ) -> str:
        """Tek bir adayı ffmpeg yedeğiyle indirir, doğrular ve yolu döndürür."""
        self._check_fallback_stop(task_id)
        self._validate_network_target(url)
        if audio_url:
            self._validate_network_target(audio_url)
        fallback = FfmpegDownloader(
            task,
            self.config,
            self._progress_callback(task_id),
            self._status_callback(task_id),
            self._log_callback(task_id),
            url=url,
            audio_url=audio_url,
        )
        with self.lock:
            self.controllers[task_id] = fallback
            if task_id in self.pause_requested:
                fallback.pause()
            if task_id in self.cancel_requested:
                fallback.cancel()
        try:
            path = fallback.run()
            if not path:
                raise FallbackError("FFmpeg boş dosya yolu döndürdü.")
            try:
                self._validate_final_media(task, path)
            except BaseException:
                self._discard_paths([path])
                raise
            return path
        except FallbackPaused as exc:
            fallback.cleanup()
            raise TaskPaused() from exc
        except FallbackCanceled as exc:
            fallback.cleanup()
            raise TaskCanceled() from exc
        except BaseException:
            fallback.cleanup()
            raise

    def _recover_via_page_ytdlp(
        self,
        task_id: str,
        task: DownloadTask,
        source_url: str,
    ) -> str:
        """Medya adresi çalışmazsa asıl video sayfasını yt-dlp ile indirmeyi dener.

        Yakalanan CDN/DASH adresleri (ör. okcdn.ru) kısa ömürlü imzalı olabilir
        ve HTTP 400/403 döndürebilir. Görevin sayfa adresi hâlâ geçerliyse
        yt-dlp sayfadaki iframe'leri ve site çıkarıcılarını (ör.
        ``ok.ru/videoembed``) kullanarak videoyu bulabilir.
        """
        pages: list[str] = []
        seen: set[str] = set()
        for raw in (
            getattr(task, "page_url", ""),
            getattr(task, "referer", ""),
        ):
            page = str(raw or "").strip()
            if not is_http_url(page):
                continue
            if DownloadManager._same_page(page, source_url):
                continue
            key = DownloadManager._page_key(page) or page
            if key in seen:
                continue
            seen.add(key)
            pages.append(page)
        if not pages:
            return ""

        quality = str(task.quality or "best")
        original_title = str(task.title or "").strip()
        for page in pages:
            self._check_fallback_stop(task_id)
            try:
                self._validate_network_target(page)
            except PermanentDownloadError as exc:
                self._log_callback(task_id)(
                    f"Güvenlik nedeniyle sayfa yedeği atlandı: {redact_text(str(exc), 160)}"
                )
                continue
            self._log_callback(task_id)(
                f"Video sayfası yt-dlp ile deneniyor: {page[:200]}"
            )
            self._status_callback(task_id)("analyzing", t("task.detail.analyzing"))
            page_kind = (
                task.kind
                if task.kind in {"hls", "dash", "direct"}
                else "direct"
            )
            page_task = replace(
                task,
                url=page,
                audio_url="",
                referer="",
                kind=page_kind,
            )
            def metadata_cb(
                metadata: dict,
                _title: str = original_title,
                _cb=self._metadata_callback(task_id),
            ) -> None:
                cleaned = dict(metadata or {})
                # Sayfa çıkarıcıları bazen anlamsız başlık (ör. alan adı)
                # döndürür; kullanıcının gördüğü anlamlı görev başlığını koru.
                if _title and not is_http_url(_title):
                    cleaned["title"] = _title
                _cb(cleaned)

            downloader = YtDlpDownloader(
                page_task,
                self.config,
                self._progress_callback(task_id),
                self._status_callback(task_id),
                self._log_callback(task_id),
                metadata_cb,
                audio_only=(quality == "audio"),
            )
            with self.lock:
                self.controllers[task_id] = downloader
                if task_id in self.pause_requested:
                    downloader.pause()
                if task_id in self.cancel_requested:
                    downloader.cancel()
            try:
                path = downloader.run()
            except YtPaused as exc:
                raise TaskPaused() from exc
            except YtCanceled as exc:
                raise TaskCanceled() from exc
            except Exception as exc:
                self._check_fallback_stop(task_id)
                self._log_callback(task_id)(f"Sayfa yt-dlp başarısız: {exc}")
                continue
            self._check_fallback_stop(task_id)
            try:
                self._validate_final_media(task, path)
            except Exception as exc:
                self._discard_paths([path])
                self._log_callback(task_id)(
                    f"Sayfa indirmesi doğrulanamadı: {exc}"
                )
                continue
            with self.lock:
                task.url = page
                task.kind = "page"
                task.audio_url = ""
                if DownloadManager._same_page(task.referer, page):
                    task.referer = ""
                task.updated_at = now()
            self._log_callback(task_id)("Video sayfasından indirme başarılı.")
            return path
        return ""

    def _recover_with_fallback(
        self,
        task_id: str,
        task: DownloadTask,
        primary_error: BaseException,
        *,
        source_url: str,
        source_audio_url: str,
    ) -> str:
        """Birincil indirme başarısız olunca ffmpeg ve sayfa taramasıyla kurtarır.

        Sıra: (1) ana adres + varsa eşleşen ses adresi, (2) görev sayfası ve
        kaynak adres taranarak bulunan HLS/DASH/direct adaylar ve ayrı
        ses/görüntü çiftleri. Başarılı olursa dosya yolunu, olmazsa boş metni
        döndürür. Duraklatma/iptal istisnaları çağırana iletilir.
        """
        self._check_fallback_stop(task_id)
        if not FfmpegDownloader.available():
            self._log_callback(task_id)(
                "ffmpeg bulunamadı; alternatif indirme yöntemi kullanılamıyor."
            )
            return ""
        log.info(
            "Ana indirme başarısız, ffmpeg yedeği deneniyor: %s (%s)",
            task_id,
            redact_text(str(primary_error), 500),
        )
        self._log_callback(task_id)(f"Ana indirme başarısız: {primary_error}")
        self._status_callback(task_id)("downloading", t("task.detail.fallback"))

        quality = str(task.quality or "best")
        attempted: set[tuple[str, str]] = set()
        attempts = 0
        errors: list[str] = []

        def try_candidate(url: str, audio_url: str = "", context: str = "") -> str:
            nonlocal attempts
            self._check_fallback_stop(task_id)
            video = str(url or "").strip()
            audio = str(audio_url or "").strip()
            if audio == video:
                audio = ""
            if quality == "audio":
                # Ses kalitesinde ayrı ses adresi varsa onu doğrudan indir;
                # görüntü varyantından ses çıkarmaya çalışmak boşa gider.
                if audio and is_http_url(audio):
                    video = audio
                audio = ""
            if not is_http_url(video):
                return ""
            allow_local = self._allow_local_network()
            if not url_allowed(video, allow_private=allow_local):
                self._log_callback(task_id)(
                    f"Güvenlik: yerel ağ adresi atlandı: {redact_url(video, 160)}"
                )
                return ""
            if audio and not url_allowed(audio, allow_private=allow_local):
                self._log_callback(task_id)(
                    f"Güvenlik: yerel ağ adresi atlandı: {redact_url(audio, 160)}"
                )
                audio = ""
            key = (video, audio)
            if key in attempted or attempts >= MAX_FALLBACK_CANDIDATES:
                return ""
            attempted.add(key)
            attempts += 1
            suffix = f" + {redact_url(audio, 160)}" if audio else ""
            self._log_callback(task_id)(
                f"FFmpeg yedeği ({attempts}/{MAX_FALLBACK_CANDIDATES}) "
                f"[{context or 'aday'}]: {redact_url(video, 200)}{suffix}"
            )
            try:
                path = self._run_ffmpeg_candidate(task_id, task, video, audio)
            except (TaskPaused, TaskCanceled):
                raise
            except Exception as exc:
                errors.append(str(exc))
                self._log_callback(task_id)(f"FFmpeg yedeği başarısız: {exc}")
                self._status_callback(task_id)(
                    "downloading", t("task.detail.fallback")
                )
                return ""
            with self.lock:
                task.url = video
                task.audio_url = ""
                task.updated_at = now()
            self._log_callback(task_id)("FFmpeg yedeği başarılı.")
            return path

        # 1) Ana adres (ve varsa eşleşen ses adresi) ffmpeg ile denenir.
        path = try_candidate(source_url, source_audio_url, "ana adres")
        if path:
            return path
        if source_audio_url and source_url and quality != "audio":
            # FfmpegDownloader çift modda başarısız olursa aynı adresi tek
            # başına da dener; bu anahtarı ikinci kez denemeyi engelle.
            attempted.add((str(source_url).strip(), ""))

        # 1.5) Ana adres çalışmadıysa (ör. süresi dolmuş imzalı CDN adresi)
        # asıl video sayfasını yt-dlp ile çöz: iframe ve site çıkarıcıları
        # (ok.ru/videoembed gibi) bu yoldan çalışır.
        path = self._recover_via_page_ytdlp(task_id, task, source_url)
        if path:
            return path

        # 2) Sayfa kaynağı taranır: HTML/JS içindeki manifest ve medya
        # adresleri ile HLS master listelerindeki ayrı ses/görüntü çiftleri.
        referer = str(task.referer or "").strip()
        page_url = str(task.page_url or "").strip()
        sniff_pages: list[str] = []
        for page in (page_url, referer, source_url):
            if is_http_url(page) and page not in sniff_pages:
                sniff_pages.append(page)

        allow_local = self._allow_local_network()
        for page in sniff_pages:
            self._check_fallback_stop(task_id)
            if attempts >= MAX_FALLBACK_CANDIDATES:
                break
            if not url_allowed(page, allow_private=allow_local):
                self._log_callback(task_id)(
                    "Güvenlik: yerel ağ adresi atlandı: "
                    + redact_url(page, 160)
                )
                continue
            self._status_callback(task_id)("analyzing", t("task.detail.sniffing"))
            self._log_callback(task_id)(f"Sayfa taranıyor: {page[:200]}")
            try:
                streams = sniff_page(
                    page,
                    config=self.config,
                    referer=referer if referer and referer != page else "",
                )
            except Exception as exc:
                self._log_callback(task_id)(f"Sayfa taraması başarısız: {exc}")
                streams = []
            if not streams:
                self._log_callback(task_id)("Sayfada medya bağlantısı bulunamadı.")
                continue
            self._log_callback(task_id)(
                f"Sayfada {len(streams)} medya bağlantısı bulundu."
            )
            self._status_callback(task_id)("downloading", t("task.detail.fallback"))

            # HLS master listelerini şimdiden çöz: ayrı ses/görüntü çiftleri
            # tek URL denemesinden daha güvenilirdir.
            for stream in streams[:5]:
                if attempts >= MAX_FALLBACK_CANDIDATES:
                    break
                if stream.kind not in {"hls", "dash"}:
                    continue
                if not url_allowed(stream.url, allow_private=allow_local):
                    self._log_callback(task_id)(
                        "Güvenlik: yerel ağ adresi atlandı: "
                        + redact_url(stream.url, 160)
                    )
                    continue
                stream_referer = page if page != stream.url else (referer or "")
                try:
                    if stream.kind == "dash":
                        pairs = fetch_dash_candidates(
                            stream.url,
                            config=self.config,
                            referer=stream_referer,
                            quality=quality,
                        )
                    else:
                        pairs = fetch_hls_candidates(
                            stream.url,
                            config=self.config,
                            referer=stream_referer,
                            quality=quality,
                        )
                except Exception:
                    pairs = []
                for pair in pairs[:3]:
                    path = try_candidate(pair.url, pair.audio_url, pair.kind or stream.kind)
                    if path:
                        return path
                    if attempts >= MAX_FALLBACK_CANDIDATES:
                        break

            for candidate in build_download_candidates(
                streams,
                audio_only=(quality == "audio"),
                allow_private=allow_local,
            ):
                if attempts >= MAX_FALLBACK_CANDIDATES:
                    break
                path = try_candidate(
                    candidate.url,
                    candidate.audio_url,
                    candidate.kind or "sayfa",
                )
                if path:
                    return path

        if errors:
            log.info(
                "FFmpeg yedeği başarısız oldu (%s deneme): %s",
                len(errors),
                redact_text(str(errors[-1]), 500),
            )
        return ""

    def _run_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            with self.lock:
                self.active_ids.discard(task_id)
                self.controllers.pop(task_id, None)
            return
        try:
            if task_id in self.cancel_requested:
                raise TaskCanceled()
            if task_id in self.pause_requested:
                raise TaskPaused()

            mode = self._mode_for(task)
            log.info("Görev başlıyor: %s mod=%s", task_id, mode)
            self._validate_network_target(str(task.url or ""))
            if task.audio_url:
                self._validate_network_target(str(task.audio_url))

            # Ses+görüntü eşleştirme: kullanıcı ister ses-only ister
            # görüntü-only yakalamayı seçsin, aynı sayfadaki tamamlayıcı akışı
            # bul. HLS/DASH medya listelerinde yt-dlp biçim bilgisi çoğu zaman
            # güvenilmez olduğu için uygulamanın kendi probe etiketleri kullanılır.
            if str(task.quality or "best") != "audio":
                try:
                    self._prepare_av_pair(task)
                    self._save_locked()
                except Exception:
                    log.exception("Ses/görüntü eşleştirmesi başarısız: %s", task_id)

            source_url = str(task.url or "")
            source_audio_url = str(task.audio_url or "")
            try:
                path = self._run_primary(task, task_id, mode)
            except (TaskPaused, DirectPaused, YtPaused, FallbackPaused):
                raise
            except (TaskCanceled, DirectCanceled, YtCanceled, FallbackCanceled):
                raise
            except Exception as primary_error:
                if task_id in self.cancel_requested:
                    raise TaskCanceled()
                if task_id in self.pause_requested:
                    raise TaskPaused()
                if not self._should_try_fallback(primary_error, task_id):
                    raise
                path = self._recover_with_fallback(
                    task_id,
                    task,
                    primary_error,
                    source_url=source_url,
                    source_audio_url=source_audio_url,
                )
                if not path:
                    raise

            with self.lock:
                if task_id in self.cancel_requested:
                    raise TaskCanceled()
                path = self._organize_download(path)
                task.status = "completed"
                task.progress = 100.0
                task.filepath = path
                task.audio_url = ""
                task.speed = 0.0
                task.eta = 0
                task.error = ""
                task.detail = t("task.status.completed")
                task.auto_resume = False
                size = file_size(path)
                if size:
                    task.total = size
                    task.downloaded = size
                task.updated_at = now()
                self._record_completed_stat(size or task.downloaded)
                self._save_locked()
                log.info("Görev tamamlandı: %s -> %s", task_id, path)
                self._check_finish_action_locked()

        except (TaskPaused, DirectPaused, YtPaused, FallbackPaused):
            with self.lock:
                task = self.tasks.get(task_id)
                if task is not None:
                    task.status = "paused"
                    task.speed = 0.0
                    task.eta = 0
                    task.detail = t("task.status.paused")
                    task.updated_at = now()
                self._save_locked()
            log.info("Görev duraklatıldı: %s", task_id)

        except (TaskCanceled, DirectCanceled, YtCanceled, FallbackCanceled):
            with self.lock:
                controller = self.controllers.get(task_id)
            cleanup = getattr(controller, "cleanup", None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    log.exception("İptal temizliği başarısız")
            with self.lock:
                task = self.tasks.get(task_id)
                if task is not None:
                    task.status = "canceled"
                    task.speed = 0.0
                    task.eta = 0
                    task.detail = t("task.status.canceled")
                    task.auto_resume = False
                    task.updated_at = now()
                self._cleanup_parts(task_id)
                self._save_locked()
            log.info("Görev iptal edildi: %s", task_id)

        except DownloadError as exc:
            with self.lock:
                task = self.tasks.get(task_id)
                retried = False
                if task is not None:
                    if task_id in self.cancel_requested:
                        task.status = "canceled"
                        task.detail = t("task.status.canceled")
                    elif task_id in self.pause_requested:
                        task.status = "paused"
                        task.detail = t("task.status.paused")
                    else:
                        retried = self._maybe_auto_retry_locked(task, exc)
                    task.error = clean_error(redact_text(str(exc)))
                    task.speed = 0.0
                    task.eta = 0
                    if not retried and task.status not in {"canceled", "paused"}:
                        task.status = "error"
                        task.detail = t("task.status.error")
                        self._record_error_stat()
                    task.updated_at = now()
                self._save_locked()
            if retried:
                log.warning(
                    "Görev otomatik yeniden denemeye alındı %s: %s",
                    task_id,
                    redact_text(str(exc)),
                )
            else:
                log.warning(
                    "Görev hatası %s: %s", task_id, redact_text(str(exc))
                )

        except Exception as exc:
            log.exception("Beklenmeyen görev hatası: %s", task_id)
            with self.lock:
                task = self.tasks.get(task_id)
                if task is not None:
                    task.status = "error"
                    task.error = clean_error(
                        redact_text(f"Beklenmeyen hata: {exc}")
                    )
                    task.speed = 0.0
                    task.eta = 0
                    task.detail = t("task.status.error")
                    task.updated_at = now()
                    self._record_error_stat()
                self._save_locked()

        finally:
            with self.lock:
                self.active_ids.discard(task_id)
                self.controllers.pop(task_id, None)
                self.threads.pop(task_id, None)
                self.pause_requested.discard(task_id)
                self.cancel_requested.discard(task_id)
                if task_id not in self.tasks:
                    # Kuyruk temizlendiyse çalışan görevin geçici parçaları
                    # sonraki açılışı beklemeden silinir.
                    self._cleanup_parts(task_id)
                self._save_locked(throttle=False)
            self._wake.set()

    # -------------------------------------------------------------------- shutdown
    def _check_finish_action_locked(self) -> None:
        action = str(self.config.get("shutdown_on_finish", "none") or "none")
        if action not in {"shutdown", "suspend"}:
            return
        if self._finish_action_done:
            return
        remaining = [
            t for t in self.tasks.values()
            if t.status in ACTIVE_STATUSES or t.status in {"queued", "paused"}
        ]
        if not remaining:
            self._finish_action_done = True
            log.info("Tüm indirmeler tamamlandı, kapanış eylemi uygulanıyor: %s", action)
            cmd = ["systemctl", "poweroff"] if action == "shutdown" else ["systemctl", "suspend"]
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:
                log.error("Kapanış eylemi başarısız: %s", exc)

    def check_playlist(self, url: str) -> dict | None:
        from .ytdlp import extract_playlist_info
        self._validate_network_target(url)
        cookies = str(self.config.get("cookies_browser", "none") or "none")
        return extract_playlist_info(
            url,
            cookies_browser=cookies,
            cookies_file=str(self.config.get("cookies_file", "") or ""),
            proxy=str(self.config.get("proxy", "") or ""),
            ssl_verify=bool(self.config.get("ssl_verify", True)),
            allow_remote_components=bool(
                self.config.get("allow_remote_components", False)
            ),
            allow_local_network=self._allow_local_network(),
        )

    def add_playlist_items(self, items: list[dict], quality: str | None = None) -> int:
        count = 0
        for item in items:
            item_url = item.get("url")
            if not item_url:
                continue
            try:
                _, dup = self.add_url(
                    item_url,
                    quality=quality,
                    title=item.get("title", ""),
                )
                if not dup:
                    count += 1
            except Exception:
                pass
        return count

    def shutdown(self, timeout: float = 6.0) -> None:
        log.info("İndirme yöneticisi kapatılıyor")
        self._shutting_down = True
        with self.lock:
            self._stop.set()
            self._wake.set()
            for task in self.tasks.values():
                if task.status in ACTIVE_STATUSES or task.status == "queued":
                    task.auto_resume = True
                    if task.status == "queued":
                        task.status = "paused"
                        task.detail = t("task.detail.app_closed")
                    elif task.status in ACTIVE_STATUSES:
                        task.status = "pausing"
                        task.detail = t("task.detail.app_closing")
                        self.pause_requested.add(task.id)
                        controller = self.controllers.get(task.id)
                        if controller is not None:
                            try:
                                controller.pause()
                            except Exception:
                                pass
            self._save_locked(throttle=False)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if not self.active_ids:
                    break
            time.sleep(0.1)
        self.save_now()
