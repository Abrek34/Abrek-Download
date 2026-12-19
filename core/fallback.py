"""yt-dlp başarısız olduğunda ffmpeg ile indirme ve birleştirme yedeği.

Bu modül özellikle ayrı ses ve görüntü akışı sunan HLS/DASH yayınlarında ve
doğrudan medya adreslerinde devreye girer. ffmpeg tek bir manifestten iki
akışı da alabiliyorsa tek komutla, ayrı adresler verilmişse iki girdili tek
komutla indirir; MP4 kabı olmazsa MKV kabını dener. Çıktıda beklenen ses ve
görüntü akışları yoksa dosyayı başarılı saymaz.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit
from urllib.request import Request

from .binaries import find_ffmpeg, probe_file_streams
from .config import PARTS_DIR
from .errors import DownloadError
from .guard_proxy import GuardProxy
from .i18n import t
from .netguard import BlockedUrlError, validate_url
from .sniff import fetch_hls_candidates, fetch_text
from .utils import (
    USER_AGENT,
    cookies_file_path,
    is_http_url,
    load_cookie_jar,
    normalize_proxy,
    sanitize_filename,
    strip_ansi,
    unique_path,
)

ProgressCallback = Callable[[int, int, float, float, int], None]
StatusCallback = Callable[[str, str], None]
LogCallback = Callable[[str], None]

_PROGRESS_KEYS = {
    "frame",
    "fps",
    "stream_0_0_q",
    "bitrate",
    "total_size",
    "out_time_us",
    "out_time_ms",
    "out_time",
    "dup_frames",
    "drop_frames",
    "speed",
}


class FallbackError(DownloadError):
    """ffmpeg yedek indirme denemesi başarısız oldu."""

    code = "fallback_failed"


class FallbackPaused(Exception):
    pass


class FallbackCanceled(Exception):
    pass


def _config_value(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    value = default
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
        except TypeError:
            value = getter(key)
    if key == "download_dir" and (value is None or value == "" or value == default):
        attr = getattr(config, "download_dir", None)
        if attr is not None:
            return attr
    if value is not None:
        return value
    return getattr(config, key, default)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


class FfmpegDownloader:
    """Ayrı veya birleşik ses/görüntü akışlarını ffmpeg ile indirir."""

    def __init__(
        self,
        task,
        config,
        progress_cb: ProgressCallback | None = None,
        status_cb: StatusCallback | None = None,
        log_cb: LogCallback | None = None,
        *,
        url: str | None = None,
        audio_url: str | None = None,
        audio_only: bool = False,
        video_only: bool = False,
    ):
        self.task = task
        self.config = config
        self.progress_cb = progress_cb or (lambda *_args: None)
        self.status_cb = status_cb or (lambda *_args: None)
        self.log_cb = log_cb or (lambda *_line: None)
        self.audio_only = bool(audio_only)
        self.video_only = bool(video_only)
        self.url = str(
            url if url is not None else getattr(task, "url", "") or ""
        ).strip()
        if audio_url is not None:
            default_audio = audio_url
        elif self.audio_only or self.video_only:
            default_audio = ""
        else:
            default_audio = getattr(task, "audio_url", "") or ""
        self.audio_url = str(default_audio or "").strip()
        if self.audio_url == self.url:
            self.audio_url = ""
        try:
            self.quality = str(getattr(task, "quality", "best") or "best").strip().lower()
        except Exception:
            self.quality = "best"
        output_dir = _config_value(config, "download_dir", "") or "."
        self.output_dir = Path(str(output_dir)).expanduser()
        task_id = str(getattr(task, "id", "") or "task")
        self.part_dir = Path(PARTS_DIR) / task_id
        try:
            self.duration = max(0, int(getattr(task, "duration", 0) or 0))
        except (TypeError, ValueError):
            self.duration = 0

        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._proc_lock = threading.Lock()
        self._tmp_paths: list[Path] = []
        self._tail: list[str] = []
        self._cookie_jar: MozillaCookieJar | None = None
        self._cookie_jar_loaded = False
        self._cookie_lock = threading.RLock()
        self._hls_cache: dict[str, bool] = {}
        self._start_time = time.time()
        self._guard_proxy: GuardProxy | None = None
        self._guard_proxy_lock = threading.RLock()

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

        threading.Thread(
            target=killer,
            name="videoavci-ffmpeg-killer",
            daemon=True,
        ).start()

    def _check_stop(self) -> None:
        if self.cancel_event.is_set():
            raise FallbackCanceled()
        if self.pause_event.is_set():
            raise FallbackPaused()

    @staticmethod
    def available() -> bool:
        return bool(find_ffmpeg())

    # ------------------------------------------------------------------ helpers
    def _allow_private(self) -> bool:
        try:
            return bool(_config_value(self.config, "allow_local_network", False))
        except Exception:
            return False

    def _ssl_verify(self) -> bool:
        try:
            return bool(_config_value(self.config, "ssl_verify", True))
        except Exception:
            return True

    def _validate_target(self, url: str) -> None:
        """İndirme girdisini SSRF'ye karşı doğrular; engellenirse FallbackError."""
        text = str(url or "").strip()
        if not is_http_url(text):
            raise FallbackError(t("fallback.invalid_url"))
        try:
            validate_url(text, allow_private=self._allow_private(), resolve=True)
        except BlockedUrlError as exc:
            raise FallbackError(str(exc)) from exc

    def _candidate_allowed(self, url: str) -> bool:
        text = str(url or "").strip()
        if not is_http_url(text):
            return False
        try:
            validate_url(text, allow_private=self._allow_private(), resolve=True)
        except BlockedUrlError:
            return False
        return True

    def _guard_headers(self, url: str) -> dict[str, str]:
        """Proxy'nin hedef isteğe ekleyeceği hassas başlıklar."""
        headers: dict[str, str] = {}
        referer = self._referer()
        if referer:
            headers["Referer"] = referer
        cookie = self._cookie_header(url)
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _header_injection_needed(self) -> bool:
        if self._referer():
            return True
        try:
            return bool(cookies_file_path(_config_value(self.config, "cookies_file", "")))
        except Exception:
            return False

    def _new_guard_proxy(self) -> GuardProxy:
        owner_ref = weakref.ref(self)

        def provider(url: str) -> dict[str, str]:
            owner = owner_ref()
            if owner is None:
                return {}
            return owner._guard_headers(url)

        return GuardProxy(
            allow_private=self._allow_private(),
            upstream_proxy=str(_config_value(self.config, "proxy", "") or ""),
            header_provider=provider,
            ssl_verify=self._ssl_verify(),
            enable_mitm=self._header_injection_needed(),
        )

    def _ensure_guard_proxy(self) -> GuardProxy:
        with self._guard_proxy_lock:
            proxy = self._guard_proxy
            if proxy is None:
                proxy = self._new_guard_proxy()
                proxy.start()
                self._guard_proxy = proxy
            return proxy

    def _close_guard_proxy(self) -> None:
        with self._guard_proxy_lock:
            proxy = self._guard_proxy
            self._guard_proxy = None
        if proxy is not None:
            proxy.close()

    @contextmanager
    def _guard_session(self):
        """Bir indirme denemesi boyunca tek filtreli proxy'yi paylaşır."""
        created = False
        with self._guard_proxy_lock:
            proxy = self._guard_proxy
            if proxy is None:
                proxy = self._new_guard_proxy()
                proxy.start()
                self._guard_proxy = proxy
                created = True
        try:
            yield proxy
        finally:
            if created:
                self._close_guard_proxy()

    def __del__(self) -> None:
        try:
            self._close_guard_proxy()
        except Exception:
            pass

    def _referer(self) -> str:
        value = (
            getattr(self.task, "referer", "")
            or getattr(self.task, "page_url", "")
            or ""
        )
        return str(value or "").strip().replace("\r", "").replace("\n", "")

    def _cookies_for(self, url: str) -> Any:
        """Çerez dosyasını yükler; yalnızca adrese uygun çerezleri döndürür."""
        if not self._cookie_jar_loaded:
            with self._cookie_lock:
                if not self._cookie_jar_loaded:
                    self._cookie_jar_loaded = True
                    path = cookies_file_path(_config_value(self.config, "cookies_file", ""))
                    if path:
                        try:
                            # Host-only çerezler (domain_specified=False) alt alan
                            # adlarına gönderilmemelidir; ortak yükleyici sıkı
                            # politikayı, boyut ve dosya güvenliği denetimlerini
                            # uygular.
                            self._cookie_jar = load_cookie_jar(path)
                        except Exception:
                            self._cookie_jar = None
        return self._cookie_jar

    def _cookie_header(self, url: str) -> str:
        jar = self._cookies_for(url)
        if jar is None:
            return ""
        try:
            request = Request(url)
            jar.add_cookie_header(request)
            header = request.get_header("Cookie") or ""
        except Exception:
            return ""
        # Başlık satırı bölünmesini ve denetim karakterlerini engelle.
        header = re.sub(r"[\r\n]+", "", str(header))
        return header[:8000]

    def _input_args(self, url: str) -> list[str]:
        """HTTP girdisi için ffmpeg ağ seçeneklerini üretir.

        Çerez/referer gibi hassas başlıklar ve kullanıcı proxy kimlik bilgileri
        argv'ye girmez; filtreli yerel proxy üzerinden enjekte edilir.
        """
        args: list[str] = []
        text = str(url or "")
        if not text.lower().startswith(("http://", "https://")):
            return args
        self._validate_target(text)
        proxy = self._ensure_guard_proxy()
        args += ["-rw_timeout", "30000000"]
        args += ["-user_agent", USER_AGENT]
        args += ["-http_proxy", proxy.url]
        # Manifest içindeki ikincil adreslerin file/udp gibi protokollere
        # kaçmasını engelle; proxy kullanılıyorsa httpproxy de gerekir.
        args += [
            "-protocol_whitelist",
            "http,https,tcp,tls,crypto,httpproxy",
        ]
        verify = self._ssl_verify()
        if not verify:
            args += ["-tls_verify", "0"]
        elif text.lower().startswith("https://") and proxy.enable_mitm:
            try:
                proxy.ensure_ca()
                if proxy.ca_file:
                    args += ["-ca_file", proxy.ca_file]
            except Exception as exc:
                raise FallbackError(
                    t("fallback.failed", detail=str(exc)[:200])
                ) from exc
        args += [
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
        ]
        if self._is_hls_url(url):
            # HLS listeleri standart olmayan uzantı/içerik türüyle
            # sunulabilir (ör. /m3u/<belirteç> + text/plain). ffmpeg'in
            # otomatik biçim sezgisi bu listeleri reddettiğinden HLS
            # demuxer'ını açıkça zorluyor ve parça uzantısı denetimini
            # kapatıyoruz; aksi hâlde uzantısız segment adresleri reddedilir.
            args += [
                "-extension_picky",
                "0",
                "-allowed_extensions",
                "ALL",
                "-allowed_segment_extensions",
                "ALL",
                "-f",
                "hls",
            ]
        return args

    def _build_command(
        self,
        input_urls: list[str],
        output_path: Path,
        fmt: str,
        maps: list[str],
        extra_args: list[str] | None = None,
    ) -> list[str]:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FallbackError(t("fallback.no_ffmpeg"))
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-loglevel",
            "warning",
            "-progress",
            "pipe:1",
            "-nostats",
        ]
        for url in input_urls:
            self._validate_target(url)
            cmd += self._input_args(url)
            cmd += ["-i", url]
        cmd += ["-map_metadata", "-1"]
        cmd += maps
        if extra_args:
            cmd += extra_args
        cmd += ["-f", fmt, str(output_path)]
        return cmd

    def _base_name(self) -> str:
        title = str(getattr(self.task, "title", "") or "").strip()
        if not title:
            try:
                path = urlsplit(self.url).path.rstrip("/")
                title = unquote(Path(path).stem) if path else ""
            except Exception:
                title = ""
        if not title:
            title = "video"
        title = re.sub(
            r"\.(?:mp4|mkv|webm|mov|m4v|m4a|mp3|aac|ogg|opus|ts|m3u8|mpd)$",
            "",
            title,
            flags=re.IGNORECASE,
        )
        return sanitize_filename(title, max_len=120) or "video"

    def _new_tmp(self, extension: str) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        task_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(getattr(self.task, "id", "task")))
        path = self.output_dir / (
            f".abrek-{task_id}-{uuid.uuid4().hex[:8]}.part{extension}"
        )
        self._tmp_paths.append(path)
        return path

    def _drop_tmp(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            self._tmp_paths.remove(path)
        except ValueError:
            pass

    def _accepts_silent_video(self) -> bool:
        value = _config_value(self.config, "allow_silent_video", False)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on", "evet"}
        return bool(value)

    def _validate_output(
        self,
        path: Path,
        *,
        expect_video: bool,
        expect_audio: bool,
    ) -> None:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise FallbackError(t("fallback.output_missing", error=exc)) from exc
        if size <= 0:
            raise FallbackError(t("fallback.output_empty"))
        streams = probe_file_streams(str(path))
        if streams is None:
            # ffprobe/ffmpeg doğrulaması yoksa boş olmayan dosyayı kabul et.
            return
        has_video, has_audio = streams
        if expect_video and not has_video:
            raise FallbackError(t("fallback.no_video_stream"))
        if expect_audio and not has_audio:
            raise FallbackError(t("fallback.no_audio_stream"))
        if not expect_video and has_video:
            raise FallbackError(t("fallback.unexpected_video_stream"))

    def _environment(self) -> dict[str, str]:
        # Kullanıcı proxy kimlik bilgileri ve harici proxy değişkenleri alt
        # sürece sızmasın; ffmpeg yalnızca filtreli yerel proxy'yi kullanır.
        from .guard_proxy import safe_subprocess_env

        return safe_subprocess_env()

    def _emit_progress(
        self,
        state: dict[str, Any],
        force: bool = False,
    ) -> None:
        now_time = time.monotonic()
        if not force and now_time - float(state.get("last_emit", 0.0)) < 0.2:
            return
        state["last_emit"] = now_time
        downloaded = max(0, int(state.get("bytes", 0)))
        seconds = max(0.0, float(state.get("time_us", 0)) / 1_000_000.0)
        percent = 0.0
        eta = 0
        if self.duration > 0:
            percent = max(0.0, min(100.0, (seconds / self.duration) * 100.0))
            eta = max(0, int(round(self.duration - seconds)))
        speed = float(state.get("speed", 0.0))
        if downloaded > 0:
            last_time = float(state.get("last_time", now_time))
            last_bytes = int(state.get("last_bytes", 0))
            elapsed = now_time - last_time
            if elapsed >= 0.1 and downloaded >= last_bytes:
                instant = max(0.0, (downloaded - last_bytes) / elapsed)
                if instant > 0:
                    speed = instant if speed <= 0 else (speed * 0.7 + instant * 0.3)
                    state["speed"] = speed
                state["last_time"] = now_time
                state["last_bytes"] = downloaded
        self.progress_cb(downloaded, 0, percent, speed, eta)

    def _handle_line(self, line: str, state: dict[str, Any]) -> None:
        clean = strip_ansi(line).rstrip("\r\n")
        if not clean:
            return
        if clean.startswith("progress="):
            if clean.strip() == "progress=end":
                self._emit_progress(state, force=True)
            return
        key, separator, value = clean.partition("=")
        if separator and key.strip() in _PROGRESS_KEYS:
            value = value.strip()
            if key.strip() == "total_size" and value.isdigit():
                state["bytes"] = int(value)
            elif key.strip() in {"out_time_us", "out_time_ms"} and value.isdigit():
                state["time_us"] = int(value)
            self._emit_progress(state)
            return
        self._tail.append(clean)
        if len(self._tail) > 40:
            self._tail = self._tail[-40:]

    def _run_command(self, cmd: list[str]) -> None:
        self._check_stop()
        self._tail = []
        state: dict[str, Any] = {
            "bytes": 0,
            "time_us": 0,
            "speed": 0.0,
            "last_time": time.monotonic(),
            "last_bytes": 0,
        }
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
                env=self._environment(),
            )
        except OSError as exc:
            raise FallbackError(t("fallback.start_failed", error=exc)) from exc
        with self._proc_lock:
            self._proc = proc
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    self._handle_line(line, state)
                    if self.cancel_event.is_set() or self.pause_event.is_set():
                        self._terminate()
            returncode = proc.wait()
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with self._proc_lock:
                self._proc = None
        if self.cancel_event.is_set():
            raise FallbackCanceled()
        if self.pause_event.is_set():
            raise FallbackPaused()
        if returncode != 0:
            detail = " | ".join(self._tail[-3:]).strip()
            if not detail:
                detail = t("fallback.exit_code", returncode=returncode)
            raise FallbackError(
                t("fallback.failed", detail=detail[:500])
            )

    @staticmethod
    def _redacted_command(cmd: list[str]) -> list[str]:
        """Günlüğe yazılacak komuttan çerez/başlık değerlerini gizler."""
        visible = list(cmd)
        for index, item in enumerate(visible[:-1]):
            if item in {
                "-headers",
                "-cookies",
                "-http_proxy",
                "-add-header",
                "--add-header",
                "--proxy",
                "--cookies",
            }:
                visible[index + 1] = t("fallback.hidden_value")
        return visible

    def _run_attempt(
        self,
        input_urls: list[str],
        fmt: str,
        extension: str,
        maps: list[str],
        *,
        extra_args: list[str] | None = None,
        expect_video: bool = True,
        expect_audio: bool = True,
        final_extension: str | None = None,
    ) -> str:
        self._check_stop()
        for url in input_urls:
            self._validate_target(url)
        tmp = self._new_tmp(extension)
        try:
            with self._guard_session():
                cmd = self._build_command(input_urls, tmp, fmt, maps, extra_args)
                self.log_cb(
                    t("fallback.log.prefix")
                    + " ".join(self._redacted_command(cmd))
                )
                self._run_command(cmd)
            self._validate_output(
                tmp,
                expect_video=expect_video,
                expect_audio=expect_audio,
            )
            final_ext = final_extension or extension
            target = unique_path(
                self.output_dir,
                f"{self._base_name()}{final_ext}",
            )
            os.replace(tmp, target)
            try:
                self._tmp_paths.remove(tmp)
            except ValueError:
                pass
            return str(target)
        except BaseException:
            self._drop_tmp(tmp)
            raise

    # -------------------------------------------------------------- strategies
    def _download_pair(self, video_url: str, audio_url: str) -> str:
        if not video_url or not audio_url:
            raise FallbackError(t("fallback.pair_missing_urls"))
        self._validate_target(video_url)
        self._validate_target(audio_url)
        errors: list[Exception] = []
        attempts = (
            (
                "mp4",
                ".mp4",
                ["-movflags", "+faststart"],
            ),
            (
                "matroska",
                ".mkv",
                [],
            ),
        )
        for fmt, extension, extra in attempts:
            try:
                return self._run_attempt(
                    [video_url, audio_url],
                    fmt,
                    extension,
                    [
                        "-map",
                        "0:v:0?",
                        "-map",
                        "1:a:0?",
                        "-c",
                        "copy",
                    ],
                    extra_args=extra,
                    expect_video=True,
                    expect_audio=True,
                    final_extension=extension,
                )
            except (FallbackPaused, FallbackCanceled):
                raise
            except Exception as exc:
                errors.append(exc)
        raise errors[-1] if errors else FallbackError(t("fallback.merge_failed"))

    def _download_single(self, url: str) -> str:
        self._validate_target(url)
        errors: list[Exception] = []
        for fmt, extension, extra in (
            ("mp4", ".mp4", ["-movflags", "+faststart"]),
            ("matroska", ".mkv", []),
        ):
            try:
                return self._run_attempt(
                    [url],
                    fmt,
                    extension,
                    [
                        "-map",
                        "0:v:0?",
                        "-map",
                        "0:a:0?",
                        "-c",
                        "copy",
                    ],
                    extra_args=extra,
                    expect_video=True,
                    expect_audio=not self._accepts_silent_video(),
                    final_extension=extension,
                )
            except (FallbackPaused, FallbackCanceled):
                raise
            except Exception as exc:
                errors.append(exc)
        # Tek URL'lik HLS master ayrı ses/görüntü listelerine işaret ediyorsa
        # bunları çıkarıp iki girdili komutla yeniden dene.
        if self._is_hls_url(url):
            try:
                pairs = fetch_hls_candidates(
                    url,
                    config=self.config,
                    referer=self._referer(),
                    quality=self.quality,
                )
            except Exception:
                pairs = []
            if pairs:
                self.log_cb(t("fallback.hls_pairs_found", count=len(pairs)))
            for candidate in pairs:
                if not candidate or not self._candidate_allowed(candidate.url):
                    continue
                if candidate.audio_url and not self._candidate_allowed(candidate.audio_url):
                    continue
                try:
                    return self._download_pair(candidate.url, candidate.audio_url)
                except (FallbackPaused, FallbackCanceled):
                    raise
                except Exception as exc:
                    errors.append(exc)
        raise errors[-1] if errors else FallbackError(t("fallback.ffmpeg_download_failed"))

    def _download_audio_source(self, source: str) -> str:
        self._validate_target(source)
        errors: list[Exception] = []
        try:
            return self._run_attempt(
                [source],
                "mp3",
                ".mp3",
                [
                    "-map",
                    "0:a:0?",
                    "-vn",
                    "-c:a",
                    "libmp3lame",
                    "-q:a",
                    "2",
                ],
                expect_video=False,
                expect_audio=True,
                final_extension=".mp3",
            )
        except (FallbackPaused, FallbackCanceled):
            raise
        except Exception as exc:
            errors.append(exc)
        try:
            return self._run_attempt(
                [source],
                "ipod",
                ".m4a",
                ["-map", "0:a:0?", "-vn", "-c:a", "copy"],
                expect_video=False,
                expect_audio=True,
                final_extension=".m4a",
            )
        except (FallbackPaused, FallbackCanceled):
            raise
        except Exception as exc:
            errors.append(exc)
        raise errors[-1] if errors else FallbackError(t("fallback.audio_source_failed"))

    def _download_audio_mp3(self) -> str:
        source = self.audio_url or self.url
        self._validate_target(source)
        errors: list[Exception] = []
        try:
            return self._download_audio_source(source)
        except (FallbackPaused, FallbackCanceled):
            raise
        except Exception as exc:
            errors.append(exc)
        # HLS master listesi ayrı ses grubuna işaret ediyorsa doğrudan o ses
        # varyantını indirmeyi dene (video varyantı ses içermeyebilir).
        if self._is_hls_url(source):
            try:
                pairs = fetch_hls_candidates(
                    source,
                    config=self.config,
                    referer=self._referer(),
                    quality="audio",
                )
            except Exception:
                pairs = []
            seen = {source}
            for candidate in pairs:
                if not candidate:
                    continue
                audio_source = candidate.audio_url or candidate.url
                if not audio_source or audio_source in seen:
                    continue
                if not self._candidate_allowed(audio_source):
                    continue
                seen.add(audio_source)
                self.log_cb(
                    t("fallback.audio_variant_trying", url=audio_source[:200])
                )
                try:
                    return self._download_audio_source(audio_source)
                except (FallbackPaused, FallbackCanceled):
                    raise
                except Exception as exc:
                    errors.append(exc)
        raise errors[-1] if errors else FallbackError("Ses indirilemedi.")

    def _download_audio_stream(self) -> str:
        self._validate_target(self.url)
        errors: list[Exception] = []
        for fmt, extension in (("ipod", ".m4a"), ("matroska", ".mka")):
            try:
                return self._run_attempt(
                    [self.url],
                    fmt,
                    extension,
                    ["-map", "0:a:0?", "-vn", "-c:a", "copy"],
                    expect_video=False,
                    expect_audio=True,
                    final_extension=extension,
                )
            except (FallbackPaused, FallbackCanceled):
                raise
            except Exception as exc:
                errors.append(exc)
        raise errors[-1] if errors else FallbackError(t("fallback.audio_stream_failed"))

    def _download_video_stream(self) -> str:
        self._validate_target(self.url)
        errors: list[Exception] = []
        for fmt, extension, extra in (
            ("mp4", ".mp4", ["-movflags", "+faststart"]),
            ("matroska", ".mkv", []),
        ):
            try:
                return self._run_attempt(
                    [self.url],
                    fmt,
                    extension,
                    ["-map", "0:v:0?", "-an", "-c", "copy"],
                    extra_args=extra,
                    expect_video=True,
                    expect_audio=False,
                    final_extension=extension,
                )
            except (FallbackPaused, FallbackCanceled):
                raise
            except Exception as exc:
                errors.append(exc)
        raise errors[-1] if errors else FallbackError(t("fallback.video_stream_failed"))

    @staticmethod
    def _looks_like_hls(url: str) -> bool:
        try:
            path = urlsplit(str(url or "")).path.lower()
        except ValueError:
            path = str(url or "").lower()
        return path.endswith((".m3u8", ".m3u")) or ".m3u8" in path

    def _is_hls_url(self, url: str) -> bool:
        """Adresin HLS listesi olup olmadığını uzantıya ve içeriğe bakarak sezer."""
        raw = str(url or "").strip()
        if not raw:
            return False
        if raw in self._hls_cache:
            return self._hls_cache[raw]
        if self._looks_like_hls(raw):
            self._hls_cache[raw] = True
            return True
        # Bilinen medya dosyaları (mp4/webm vb.) için gereksiz ağ isteği yapma.
        try:
            suffix = Path(urlsplit(raw).path).suffix.lower()
        except ValueError:
            suffix = ""
        known_media = {
            ".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".flv",
            ".mpg", ".mpeg", ".ogv", ".ts", ".m2ts", ".mpd",
            ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac",
        }
        if suffix in known_media:
            self._hls_cache[raw] = False
            return False
        kind = str(getattr(self.task, "kind", "") or "").strip().lower()
        if kind not in {"hls", "dash", "page"}:
            self._hls_cache[raw] = False
            return False
        text, _final_url, content_type = fetch_text(
            raw,
            config=self.config,
            referer=self._referer(),
            max_bytes=8192,
            timeout=(5, 10),
            accept="*/*",
        )
        is_hls = bool(
            text.lstrip()[:64].upper().startswith("#EXTM3U")
            or ("mpegurl" in content_type.lower() and text)
        )
        if not text and kind in {"hls", "dash"}:
            # İçerik okunamadıysa görev türü ipucunu koru; bu durumda ffmpeg
            # zaten başarısız olacaksa HLS zorlaması ek bir zarar vermez.
            is_hls = kind == "hls"
        self._hls_cache[raw] = is_hls
        return is_hls

    # -------------------------------------------------------------------- run
    def run(self) -> str:
        self._check_stop()
        if not self.url or not is_http_url(self.url):
            raise FallbackError(t("fallback.invalid_url"))
        self._validate_target(self.url)
        if self.audio_url:
            self._validate_target(self.audio_url)
        self.status_cb("downloading", t("task.status.downloading"))
        with self._guard_session():
            if self.audio_only:
                return self._download_audio_stream()
            if self.video_only:
                return self._download_video_stream()
            if self.quality == "audio":
                return self._download_audio_mp3()
            if self.audio_url:
                try:
                    return self._download_pair(self.url, self.audio_url)
                except (FallbackPaused, FallbackCanceled):
                    raise
                except Exception as exc:
                    self.log_cb(t("fallback.separate_merge_failed", error=exc))
                    # Çift başarısız olursa ana adresi tek başına da dene.
                    try:
                        return self._download_single(self.url)
                    except (FallbackPaused, FallbackCanceled):
                        raise
                    except Exception:
                        raise exc
            return self._download_single(self.url)

    def download(self) -> str:
        return self.run()

    def cleanup(self) -> None:
        self._close_guard_proxy()
        for path in list(self._tmp_paths):
            self._drop_tmp(path)
