"""yt-dlp tabanlı site/akış indirici."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from .binaries import ytdlp_ffmpeg_args
from .config import PARTS_DIR
from .errors import (
    DownloadError,
    DrmProtectedError,
    TransientDownloadError,
    error_from_message,
    error_from_os,
)
from .guard_proxy import GuardProxy, GuardProxyError, safe_subprocess_env
from .i18n import t
from .netguard import BlockedUrlError, validate_url
from .utils import (
    USER_AGENT,
    clean_error,
    cookies_file_path,
    human_duration,
    is_http_url,
    is_manifest_url,
    is_youtube_url,
    parse_eta_text,
    parse_number,
    parse_percent,
    parse_speed,
    sanitize_filename,
    strip_ansi,
)

ProgressCallback = Callable[[int, int, float, float, int], None]
StatusCallback = Callable[[str, str], None]
LogCallback = Callable[[str], None]
MetadataCallback = Callable[[dict], None]


class DownloadPaused(Exception):
    pass


class DownloadCanceled(Exception):
    pass


QUALITY_HEIGHTS = {"2160": 2160, "1440": 1440, "1080": 1080, "720": 720, "480": 480}


def _opaque_media_title(title: str) -> bool:
    """URL belirteci gibi görünen, insan tarafından okunamayan başlıkları sezer."""
    text = str(title or "").strip()
    if len(text) < 80 or any(char.isspace() for char in text):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9_+/=%\-]+", text))


def build_format_selector(quality: str) -> str:
    if quality == "audio":
        return "ba[ext=m4a]/ba/b"
    # Birleşik (ses+görüntü) yedeklerde iki akışı da zorunlu tut. Aksi halde
    # yt-dlp'nin ``best`` seçicisi sesi olmayan bir video-only biçime düşebilir.
    best = (
        "bv*[ext=mp4]+ba[ext=m4a]/"
        "b[ext=mp4][acodec!=?none][vcodec!=?none]/"
        "bv*+ba/b[acodec!=?none][vcodec!=?none]"
    )
    if quality == "best":
        return best
    height = QUALITY_HEIGHTS.get(quality)
    if not height:
        return best
    return (
        f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
        f"b[height<={height}][ext=mp4][acodec!=?none][vcodec!=?none]/"
        f"bv*[height<={height}]+ba/"
        f"b[height<={height}][acodec!=?none][vcodec!=?none]"
    )


def ytdlp_base_command() -> list[str]:
    return [sys.executable, "-m", "yt_dlp", "--ignore-config"]


@contextmanager
def secure_header_config(headers: dict[str, str] | None = None):
    """Hassas HTTP başlıklarını 0600 geçici yt-dlp config dosyasıyla geçirir.

    ``--add-header`` doğrudan komut satırına yazılırsa aynı kullanıcıdaki
    süreçler ve süreç izleme araçları değeri ``/proc/<pid>/cmdline``
    üzerinden okuyabilir. Bu yardımcı başlıkları yalnızca süreç sahibinin
    okuyabildiği geçici bir dosyaya yazar; yt-dlp dosyayı
    ``--config-locations`` ile yükler. Başlık yoksa argv değişmez.
    """
    clean: list[tuple[str, str]] = []
    for name, value in (headers or {}).items():
        header = str(name or "").strip()
        text = str(value or "").strip()
        if not header or not text or any(char in header for char in "\r\n:"):
            continue
        # Başlık satırı bölünmesini engelle; değer tek satırda kalmalı.
        text = text.replace("\r", " ").replace("\n", " ")
        clean.append((header, text))
    if not clean:
        yield []
        return

    directory = tempfile.mkdtemp(prefix="abrek-ytdlp-headers-")
    try:
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        path = os.path.join(directory, "headers.conf")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for header, value in clean:
                handle.write(
                    "--add-header " + shlex.quote(f"{header}:{value}") + "\n"
                )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        yield ["--config-locations", path]
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def ssl_verify_args(config) -> list[str]:
    """SSL doğrulama kapalıysa yt-dlp'ye güvenli olmayan bayrağı ekler.

    Yalnızca kullanıcı ayarlardan ``ssl_verify`` değerini açıkça kapatırsa
    eklenir; varsayılan olarak sertifika doğrulaması açıktır.
    """
    try:
        verify = bool(config.get("ssl_verify", True))
    except Exception:
        verify = True
    return [] if verify else ["--no-check-certificates"]


def _config_value(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    try:
        if hasattr(config, "get"):
            return config.get(key, default)
        return getattr(config, key, default)
    except Exception:
        return default


def _config_bool(config: Any, key: str, default: bool) -> bool:
    value = _config_value(config, key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "evet", "açık", "acik"}
    return bool(value)


def youtube_extra_args(
    url: str,
    config: Any = None,
    *,
    allow_remote_components: bool | None = None,
    ssl_verify: bool | None = None,
) -> list[str]:
    """YouTube için uzak JS çözücü bileşenlerini yalnızca açıkça izinliyse ekler.

    Varsayılan kapalıdır; kullanıcı ayarlardan izin vermedikçe veya SSL
    doğrulaması kapalıyken yt-dlp uzaktan bileşen indirmez.
    """
    if not is_youtube_url(url):
        return []
    if allow_remote_components is None:
        allow_remote_components = _config_bool(
            config, "allow_remote_components", False
        )
    if ssl_verify is None:
        ssl_verify = _config_bool(config, "ssl_verify", True)
    if not allow_remote_components or not ssl_verify:
        return []
    return ["--remote-components", "ejs:github"]


def ytdlp_version() -> str:
    # Önce kurulu paket meta verisini oku; alt süreç başlatmadan hızlıca döner.
    try:
        from importlib.metadata import version

        return version("yt-dlp")
    except Exception:
        pass
    try:
        from yt_dlp.version import __version__

        return str(__version__)
    except Exception:
        pass
    try:
        result = subprocess.run(
            ytdlp_base_command() + ["--version"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return (result.stdout or result.stderr or "").strip().splitlines()[0]
    except Exception:
        return t("ytdlp.unknown")


def playlist_entry_url(data: dict, entry: dict) -> str:
    """Oynatma listesi girdisinden geçerli bir video sayfası URL'si üretir.

    Bazı yt-dlp çıktılarında ``url`` alanı yalnızca video kimliğidir. Bu
    değeri doğrudan kuyruğa eklemek ``https://<kimlik>`` gibi geçersiz bir
    görev oluşturur. Yalnızca açık http(s) adreslerini veya YouTube
    kimliklerini kabul et.
    """
    if not isinstance(entry, dict):
        return ""
    for key in ("webpage_url", "url"):
        value = entry.get(key)
        if isinstance(value, str) and is_http_url(value.strip()):
            return value.strip()

    entry_id = str(entry.get("id") or "").strip()
    if not entry_id:
        return ""
    markers = " ".join(
        str(entry.get(key) or "") for key in ("ie_key", "extractor_key", "extractor")
    )
    markers += " " + " ".join(
        str(data.get(key) or "") for key in ("extractor_key", "extractor")
    )
    if "youtube" in markers.lower():
        return f"https://www.youtube.com/watch?v={entry_id}"
    return ""


def extract_playlist_info(
    url: str,
    cookies_browser: str = "none",
    referer: str = "",
    cookies_file: str = "",
    proxy: str = "",
    ssl_verify: bool = True,
    allow_remote_components: bool = False,
    allow_local_network: bool = False,
) -> dict | None:
    """Verilen URL'nin oynatma listesi olup olmadığını ve içindeki videoları döner."""
    try:
        validate_url(url, allow_private=allow_local_network, resolve=True)
    except BlockedUrlError:
        return None
    cmd = ytdlp_base_command() + [
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        "--socket-timeout", "20",
    ]
    cmd += youtube_extra_args(
        url,
        allow_remote_components=allow_remote_components,
        ssl_verify=ssl_verify,
    )
    if not ssl_verify:
        cmd += ["--no-check-certificates"]
    cookie_path = cookies_file_path(cookies_file)
    if cookie_path:
        cmd += ["--cookies", cookie_path]
    elif cookies_browser in {"brave", "firefox", "chrome", "chromium"}:
        cmd += ["--cookies-from-browser", cookies_browser]
    cmd += ["--user-agent", USER_AGENT]
    try:
        with secure_header_config(
            {"Referer": referer} if referer else None
        ) as header_args:
            with GuardProxy(
                allow_private=allow_local_network,
                upstream_proxy=proxy,
                ssl_verify=ssl_verify,
            ) as guard:
                cmd += header_args
                cmd += ["--proxy", guard.url, url]
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=safe_subprocess_env(),
                )
        if res.returncode != 0:
            return None
        data = json.loads((res.stdout or "").strip())
        if not isinstance(data, dict):
            return None
        entries = data.get("entries")
        if isinstance(entries, list) and len(entries) > 1:
            items = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                item_url = playlist_entry_url(data, entry)
                if item_url:
                    try:
                        duration = max(0, int(entry.get("duration") or 0))
                    except (TypeError, ValueError):
                        duration = 0
                    items.append({
                        "id": str(entry.get("id") or ""),
                        "title": str(entry.get("title") or "Video").strip(),
                        "url": item_url,
                        "duration": duration,
                    })
            if len(items) > 1:
                return {
                    "is_playlist": True,
                    "title": str(data.get("title") or t("ytdlp.playlist_default_title")).strip(),
                    "items": items,
                }
    except Exception:
        pass
    return None


class YtDlpDownloader:
    def __init__(
        self,
        task,
        config,
        progress_cb: ProgressCallback,
        status_cb: StatusCallback,
        log_cb: LogCallback | None = None,
        metadata_cb: MetadataCallback | None = None,
        audio_only: bool = False,
        video_only: bool = False,
    ):
        self.task = task
        self.config = config
        self.progress_cb = progress_cb
        self.status_cb = status_cb
        self.log_cb = log_cb or (lambda _line: None)
        self.metadata_cb = metadata_cb or (lambda _meta: None)
        self.audio_only = audio_only
        self.video_only = video_only

        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._proc_lock = threading.Lock()
        self._tail: list[str] = []
        self._dest_paths: list[str] = []
        self._final_hint = ""
        self._video_id = ""
        self._playlist_items = 1
        self.part_dir = PARTS_DIR / task.id
        self.final_file = self.part_dir / "final_path.txt"
        self._start_time = time.time()
        self._guard_proxy: GuardProxy | None = None

    # ------------------------------------------------------------------ events
    def pause(self) -> None:
        self.pause_event.set()
        self._terminate()

    def cancel(self) -> None:
        self.cancel_event.set()
        self._terminate()

    def _terminate(self) -> None:
        with self._proc_lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return

        def killer() -> None:
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass

        threading.Thread(target=killer, name="videoavci-ytdlp-killer", daemon=True).start()

    def _check_stop(self) -> None:
        if self.cancel_event.is_set():
            raise DownloadCanceled()
        if self.pause_event.is_set():
            raise DownloadPaused()

    # ----------------------------------------------------------------- analyze
    def _cookies_args(self) -> list[str]:
        path = cookies_file_path(self.config.get("cookies_file", ""))
        if path:
            return ["--cookies", path]
        browser = str(self.config.get("cookies_browser", "none") or "none")
        if browser in {"brave", "firefox", "chrome", "chromium"}:
            return ["--cookies-from-browser", browser]
        return []

    def _allow_private(self) -> bool:
        return _config_bool(self.config, "allow_local_network", False)

    def _ssl_verify(self) -> bool:
        return _config_bool(self.config, "ssl_verify", True)

    @contextmanager
    def _guard_session(self):
        proxy = GuardProxy(
            allow_private=self._allow_private(),
            upstream_proxy=str(self.config.get("proxy", "") or ""),
            ssl_verify=self._ssl_verify(),
            enable_mitm=False,
        )
        proxy.start()
        previous = self._guard_proxy
        self._guard_proxy = proxy
        try:
            yield proxy
        finally:
            self._guard_proxy = previous
            proxy.close()

    def _validate_target(self) -> None:
        try:
            validate_url(
                str(self.task.url or ""),
                allow_private=self._allow_private(),
                resolve=True,
            )
        except BlockedUrlError as exc:
            raise DownloadError(str(exc), code="blocked_url") from exc

    def _proxy_args(self) -> list[str]:
        proxy = self._guard_proxy
        if proxy is None:
            return []
        return ["--proxy", proxy.url]

    @contextmanager
    def _header_config(self):
        """Referer gibi hassas başlıkları argv yerine 0600 config ile geçirir."""
        referer = str(getattr(self.task, "referer", "") or "").strip()
        with secure_header_config(
            {"Referer": referer} if referer else None
        ) as args:
            yield args

    def _header_args(self) -> list[str]:
        args: list[str] = ["--user-agent", USER_AGENT]
        kind = str(getattr(self.task, "kind", "") or "").strip().lower()
        if kind in {"hls", "dash", "direct"} or is_manifest_url(
            str(getattr(self.task, "url", "") or "")
        ):
            # Bazı CDN/WAF'ler medya listelerine tarayıcı HTML Accept başlığıyla
            # 404 dönerken ``*/*`` ile normal yanıt verir. yt-dlp'nin generic
            # ayrıştırıcısı varsayılan olarak HTML Accept gönderdiğinden medya
            # görevlerinde açıkça gevşek Accept başlığı gönderiyoruz.
            args += ["--add-header", "Accept:*/*"]
        return args

    def _with_youtube_hint(self, message: str) -> str:
        if is_youtube_url(self.task.url) and "This video is not available" in message:
            return f"{message} — {t('ytdlp.youtube_unavailable_hint')}"
        return message

    def analyze(self) -> dict:
        self.status_cb("analyzing", t("task.detail.analyzing"))
        self._check_stop()
        self._validate_target()
        cmd = ytdlp_base_command() + [
            "--no-playlist",
            "--no-warnings",
            "--dump-single-json",
            "--socket-timeout",
            "30",
            "--retries",
            "3",
        ]
        cmd += youtube_extra_args(self.task.url, self.config)
        cmd += ssl_verify_args(self.config)
        cmd += self._cookies_args()
        cmd += self._header_args()
        try:
            with self._header_config() as header_args, self._guard_session() as guard:
                cmd += header_args
                cmd += ["--proxy", guard.url, self.task.url]
                self.log_cb(t("ytdlp.analyze_log", command=" ".join(cmd)))
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=150,
                    env=safe_subprocess_env(),
                )
        except subprocess.TimeoutExpired as exc:
            raise TransientDownloadError(
                t("ytdlp.analyze_timeout"),
                code="analyze_timeout",
            ) from exc
        except OSError as exc:
            raise error_from_os(exc, t("ytdlp.exec_failed")) from exc
        except GuardProxyError as exc:
            raise DownloadError(str(exc)) from exc

        self._check_stop()
        if result.returncode != 0:
            message = clean_error(result.stderr or result.stdout)
            raise error_from_message(
                self._with_youtube_hint(message or t("ytdlp.info_unavailable")),
                prefix="",
            )

        stdout = (result.stdout or "").strip()
        if not stdout:
            raise DownloadError(
                t("ytdlp.info_empty"), code="empty_analyze_output"
            )
        try:
            info = json.loads(stdout)
        except json.JSONDecodeError:
            # Bazı durumlarda stdout'un başında uyarı olabilir; son JSON satırını dene.
            info = None
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        info = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
            if info is None:
                raise DownloadError(t("ytdlp.info_invalid_json"))

        if not isinstance(info, dict):
            raise DownloadError(t("ytdlp.info_unexpected"))
        if info.get("entries"):
            entries = [entry for entry in info["entries"] if isinstance(entry, dict)]
            if not entries:
                raise DownloadError(t("ytdlp.playlist_empty"))
            info = entries[0]
            self._playlist_items = 1
        if info.get("_has_drm") or info.get("has_drm"):
            raise DrmProtectedError(
                t("error.drm")
                if t("error.drm") != "error.drm"
                else t("ytdlp.drm_unavailable")
            )
        if info.get("is_live"):
            self.log_cb(t("ytdlp.live_detected"))

        extractor = str(info.get("extractor_key") or info.get("extractor") or "")
        title = str(info.get("title") or self.task.title or "").strip()
        if extractor.lower() == "generic" and _opaque_media_title(title):
            fallback_title = str(getattr(self.task, "title", "") or "").strip()
            if (
                not fallback_title
                or is_http_url(fallback_title)
                or _opaque_media_title(fallback_title)
            ):
                fallback_title = "Video"
            title = fallback_title
        metadata = {
            "title": title,
            "duration": int(info.get("duration") or 0),
            "thumbnail": str(info.get("thumbnail") or ""),
            "extractor": extractor,
            "webpage_url": str(info.get("webpage_url") or self.task.url),
            "id": str(info.get("id") or ""),
            "live": bool(info.get("is_live")),
            "format_note": "",
        }
        self._video_id = metadata["id"]
        height = info.get("height")
        if height:
            metadata["format_note"] = f"{height}p"
        self.metadata_cb(metadata)
        self.log_cb(
            t(
                "ytdlp.analyze_done_log",
                title=metadata["title"],
                duration=human_duration(metadata["duration"]),
                extractor=metadata["extractor"],
            )
        )
        return metadata

    # ---------------------------------------------------------------- download
    def _build_download_command(
        self, header_args: list[str] | None = None
    ) -> list[str]:
        output_dir = Path(self.config.download_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        self.part_dir.mkdir(parents=True, exist_ok=True)
        try:
            if self.final_file.exists():
                self.final_file.unlink()
        except OSError:
            pass

        # Hem title hem id kısaltılmalı: bazı siteler (örn. vidmixi.com)
        # başlık/kimlik olarak uzun bir token verir; tam id + uzun title
        # 255 bayt sınırını aşar ve "File name too long"/ENOENT olur.
        kind = str(getattr(self.task, "kind", "") or "").strip().lower()
        raw_title = str(getattr(self.task, "title", "") or "").strip()
        use_task_title = (
            kind in {"hls", "dash", "direct"}
            and bool(raw_title)
            and not is_http_url(raw_title)
            and not _opaque_media_title(raw_title)
        )
        if use_task_title:
            # Generic HLS/DASH adreslerinde yt-dlp başlık yerine URL
            # belirtecini kullanır; kullanıcının gördüğü anlamlı görev
            # başlığını dosya adına yansıt.
            safe_title = sanitize_filename(raw_title, max_len=100).replace("%", "%%")
            if self.audio_only:
                template = str(output_dir / f"{safe_title} [%(id).12B].audio.%(ext)s")
            elif self.video_only:
                template = str(output_dir / f"{safe_title} [%(id).12B].video.%(ext)s")
            else:
                template = str(output_dir / f"{safe_title} [%(id).12B].%(ext)s")
        else:
            template = str(output_dir / "%(title).100B [%(id).40B].%(ext)s")
            if self.audio_only:
                # Aynı video kimliğiyle indirilen ses dosyası video dosyasının
                # üzerine yazmasın diye ayrı bir ad kullan.
                template = str(output_dir / "%(title).100B [%(id).40B].audio.%(ext)s")
            elif self.video_only:
                # Birleştirme için indirilen görüntü akışı da ayrı adlansın;
                # böylece aynı kimliği taşıyan ses dosyasıyla karışmaz.
                template = str(output_dir / "%(title).100B [%(id).40B].video.%(ext)s")
        try:
            fragments = max(1, min(8, int(self.config.get("connections", 4) or 4)))
        except (TypeError, ValueError):
            fragments = 4
        cmd = ytdlp_base_command() + [
            "--no-playlist",
            "--newline",
            "--no-colors",
            "--progress",
            "--progress-template",
            "download:@@VA_PROGRESS@@%(progress._percent_str)s|%(progress._speed_str)s|"
            "%(progress._eta_str)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
            "%(progress.total_bytes_estimate)s",
            "--print",
            "after_move:@@VA_FINAL@@%(filepath)s",
            "--print-to-file",
            "after_move:%(filepath)s",
            str(self.final_file),
            "--output",
            template,
            "--socket-timeout",
            "30",
            "--retries",
            "10",
            "--fragment-retries",
            "10",
            "--file-access-retries",
            "3",
            "--extractor-retries",
            "3",
            "--retry-sleep",
            "2",
            "--concurrent-fragments",
            str(fragments),
            "--trim-filenames",
            "180",
            # Başlıklardaki '/', ':' gibi dosya yolu parçalayıcı karakterleri
            # alt dizin oluşturmasın (ENOENT'ye yol açar). ASCII'ye sınırla.
            "--restrict-filenames",
        ]
        if self._playlist_items:
            cmd += ["--playlist-items", str(self._playlist_items)]
        quality = self.task.quality or "best"
        if self.audio_only:
            # Birleştirme için yeniden kodlamadan ses akışının kendisini al.
            cmd += ["--format", "ba[ext=m4a]/ba/b"]
        elif self.video_only:
            # Ayrı ses akışıyla birleştirilecek görüntü parçası: yt-dlp'nin
            # ses akışı aramasına gerek yok, en iyi video taşıyan biçim yeter.
            cmd += ["--format", "bv*/b"]
        else:
            cmd += ["--format", build_format_selector(quality)]
            if quality == "audio":
                cmd += ["--extract-audio", "--audio-format", "mp3", "--audio-quality", "0"]
            else:
                cmd += ["--merge-output-format", "mp4/mkv"]
                if bool(self.config.get("download_subtitles", False)):
                    langs = str(self.config.get("subtitle_langs", "tr,en") or "tr,en")
                    cmd += ["--write-subs", "--write-auto-subs", "--sub-langs", langs, "--embed-subs"]
        limit = int(self.config.get("speed_limit_kbps", 0) or 0)
        if limit > 0:
            cmd += ["--limit-rate", f"{limit}K"]
        cmd += youtube_extra_args(self.task.url, self.config)
        cmd += ytdlp_ffmpeg_args()
        cmd += ssl_verify_args(self.config)
        cmd += self._cookies_args()
        cmd += self._proxy_args()
        cmd += self._header_args()
        if header_args:
            cmd += header_args
        cmd.append(self.task.url)
        return cmd

    def _handle_line(self, line: str) -> None:
        line = strip_ansi(line).rstrip()
        if not line:
            return
        self._tail.append(line)
        if len(self._tail) > 60:
            self._tail = self._tail[-60:]

        if line.startswith("@@VA_PROGRESS@@"):
            payload = line[len("@@VA_PROGRESS@@") :]
            parts = payload.split("|")
            if len(parts) >= 6:
                percent = parse_percent(parts[0])
                speed = parse_speed(parts[1])
                eta = parse_eta_text(parts[2])
                downloaded = parse_number(parts[3])
                total = parse_number(parts[4]) or parse_number(parts[5])
                if total and downloaded > total:
                    downloaded = total
                self.progress_cb(downloaded, total, percent, speed, eta)
            return

        if line.startswith("@@VA_FINAL@@"):
            final = line[len("@@VA_FINAL@@") :].strip().strip('"')
            if final:
                self._final_hint = final
            return

        if line.startswith("[download] Destination:"):
            dest = line.split("Destination:", 1)[1].strip()
            if dest and dest not in self._dest_paths:
                self._dest_paths.append(dest)
            self.status_cb("downloading", t("task.status.downloading"))
            return
        if line.startswith("[download]") and "has already been downloaded" in line:
            self.status_cb("processing", t("task.detail.already_downloaded"))
            return
        if any(token in line for token in ("[Merger]", "[ExtractAudio]", "[FixupM3u8]", "[VideoRemuxer]", "[VideoConvertor]")):
            self.status_cb("processing", t("task.status.processing"))
            match = re.search(r'into "([^"]+)"', line)
            if match:
                self._final_hint = match.group(1)
            match = re.search(r"Destination:\s*(.+)$", line)
            if match:
                self._final_hint = match.group(1).strip()
            return
        if line.startswith("ERROR:"):
            self.log_cb(line)
            return
        if line.startswith("WARNING:"):
            self.log_cb(line)
            return
        self.log_cb(line)

    def _read_final_path(self) -> str:
        candidates = []
        try:
            content = self.final_file.read_text(encoding="utf-8").strip()
            candidates.extend(line.strip() for line in content.splitlines() if line.strip())
        except OSError:
            pass
        if self._final_hint:
            candidates.append(self._final_hint)
        candidates.extend(reversed(self._dest_paths))
        for candidate in candidates:
            candidate = candidate.strip().strip('"')
            if candidate and os.path.isfile(candidate):
                return candidate
        # Son çare: çıktı klasöründeki en yeni medya dosyası. Aynı klasörde
        # eşzamanlı indirme varsa yanlış dosyayı seçmemek için yalnızca bu
        # videonun kimliğini taşıyan dosyalara bak.
        try:
            output_dir = Path(self.config.download_dir)
            if getattr(self, "audio_only", False):
                allowed = {
                    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac",
                    ".webm", ".mp4",
                }
            elif getattr(self, "video_only", False):
                allowed = {".mp4", ".mkv", ".webm", ".mov", ".ts"}
            else:
                allowed = {".mp4", ".mkv", ".webm", ".mov", ".mp3", ".m4a", ".opus"}
            if not self._video_id:
                return ""
            id_marker = f"[{self._video_id}]"
            files = [
                path
                for path in output_dir.iterdir()
                if path.is_file()
                and id_marker in path.name
                and path.suffix.lower() in allowed
                and path.stat().st_mtime >= self._start_time - 5
                and (not getattr(self, "audio_only", False) or ".audio." in path.name)
                and (not getattr(self, "video_only", False) or ".video." in path.name)
            ]
            files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
            if files:
                return str(files[0])
        except OSError:
            pass
        return ""

    def download(self) -> str:
        self.status_cb("downloading", t("task.status.downloading"))
        self._validate_target()
        try:
            with self._header_config() as header_args, self._guard_session():
                cmd = self._build_download_command(header_args)
                self.log_cb(t("ytdlp.download_log", command=" ".join(cmd)))
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        start_new_session=True,
                        env=safe_subprocess_env(),
                    )
                except OSError as exc:
                    raise error_from_os(exc, t("ytdlp.start_failed")) from exc

                with self._proc_lock:
                    self._proc = proc
                try:
                    if proc.stdout is not None:
                        for line in proc.stdout:
                            self._handle_line(line)
                            if self.cancel_event.is_set() or self.pause_event.is_set():
                                self._terminate()
                    returncode = proc.wait()
                finally:
                    with self._proc_lock:
                        self._proc = None

                if self.cancel_event.is_set():
                    raise DownloadCanceled()
                if self.pause_event.is_set():
                    raise DownloadPaused()
                if returncode != 0:
                    message = clean_error("\n".join(self._tail[-25:]))
                    raise error_from_message(
                        self._with_youtube_hint(
                            message
                            or t("ytdlp.exit_code", returncode=returncode)
                        )
                    )
                final_path = self._read_final_path()
                if not final_path:
                    raise DownloadError(
                        t("ytdlp.final_path_missing"),
                        code="final_path_missing",
                    )
                self.status_cb("completed", t("task.status.completed"))
                return final_path
        except GuardProxyError as exc:
            raise DownloadError(str(exc)) from exc

    def run(self) -> str:
        self.analyze()
        self._check_stop()
        return self.download()

    # ----------------------------------------------------------------- cleanup
    def cleanup(self) -> None:
        # İptal edilen indirmelerin yarım dosyalarını temizle.
        for dest in self._dest_paths:
            path = Path(dest)
            try:
                if path.exists() and self.cancel_event.is_set():
                    path.unlink()
            except OSError:
                pass
            for suffix in (".part", ".ytdl", ".temp"):
                try:
                    candidate = Path(str(path) + suffix)
                    if candidate.exists():
                        candidate.unlink()
                except OSError:
                    pass
            try:
                parent = path.parent
                stem = path.stem
                for candidate in parent.glob(stem + "*.part*"):
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
            except OSError:
                pass
        shutil.rmtree(self.part_dir, ignore_errors=True)
