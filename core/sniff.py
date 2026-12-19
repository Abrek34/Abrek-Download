"""HTML sayfalarından ve HLS master listelerinden medya bağlantıları çıkarır.

yt-dlp bir sayfayı tanımadığında son çare olarak sayfanın kaynak kodundaki
``.m3u8`` / ``.mpd`` / ``.mp4`` gibi medya adresleri taranır. HLS master
listeleri ayrı ses ve görüntü parçalarına işaret ediyorsa bunlar eşleştirilip
tek dosyada birleştirilmek üzere döndürülür.
"""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from .netguard import BlockedUrlError, safe_get, url_allowed, validate_url
from .utils import (
    AUDIO_EXTENSIONS,
    USER_AGENT,
    cookies_file_path,
    is_http_url,
    is_junk_capture_url,
    new_http_session,
    parse_xml_safe,
    requests_proxies,
    url_extension,
)

DEFAULT_MAX_BYTES = 2 * 1024 * 1024
MAX_IFRAMES = 2

_MEDIA_EXT_PATTERN = (
    "m3u8|mpd|mp4|webm|m4v|mov|mkv|ts|m4a|mp3|aac|ogg|oga|opus|wav|flac"
)
_MEDIA_EXT_RE = re.compile(
    rf"\.(?:{_MEDIA_EXT_PATTERN})(?=$|[?#&;\"'\s<>)])",
    re.IGNORECASE,
)
_ABS_URL_RE = re.compile(r'(?:https?:)?//[^\s"\'<>\\`]+', re.IGNORECASE)
_QUOTED_RE = re.compile(
    r'"([^"\n\r<>]{1,4096})"'
    r"|'([^'\n\r<>]{1,4096})'"
)
_ATTR_RE = re.compile(
    r'''(?:src|href|data-src|data-url|data-file|data-video|file|url)\s*=\s*'''
    r'''(?:"([^"]+)"|'([^']+)'|([^\s"'<>`]+))''',
    re.IGNORECASE,
)
_URL_FUNC_RE = re.compile(r'''url\s*\(\s*["']?([^)"'\s]+)["']?\s*\)''', re.IGNORECASE)
_REL_TOKEN_RE = re.compile(
    rf'''(?<![A-Za-z0-9_./:-])'''
    rf'''((?:\.{{1,2}}/|/)?[A-Za-z0-9_\-./~%]+\.(?:{_MEDIA_EXT_PATTERN})'''
    rf'''(?:[?#][^\s"'<>`]*)?)'''
    # Uzantı adı başka bir sözcüğün ön eki olmasın: ``video.movie`` içinden
    # ``video.mov`` gibi sahte adresler çıkarılmamalı.
    rf'''(?=$|[\s"'<>),;])''',
    re.IGNORECASE,
)
_IFRAME_RE = re.compile(
    r'''<iframe[^>]+src\s*=\s*["']([^"']+)["']''',
    re.IGNORECASE,
)
_BASE_HREF_RE = re.compile(
    r'''<base[^>]+href\s*=\s*["']([^"']+)["']''',
    re.IGNORECASE,
)
_HLS_ATTR_RE = re.compile(r'([A-Za-z0-9-]+)=("[^"]*"|[^,]*)')
_AUDIO_WORDS = re.compile(
    r"(?:^|[^a-z0-9])(audio|sound|music|ses|m4a|mp3|aac|ogg|opus)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)
_VIDEO_WORDS = re.compile(
    r"(?:^|[^a-z0-9])(video|film|movie|clip|izle|hd|fhd|4k)(?:[^a-z0-9]|$)"
    r"|\d{3,4}p",
    re.IGNORECASE,
)
_LOW_VALUE_WORDS = re.compile(
    r"(?:^|[^a-z0-9])(preview|trailer|sample|teaser|thumb|poster|sprite|storyboard)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)
_AD_HOST_HINTS = (
    "doubleclick.",
    "googlesyndication.",
    "adservice.",
    "googleadservices.",
    "adnxs.",
    "taboola.",
    "outbrain.",
)
_VIDEO_CODEC_HINTS = (
    "avc",
    "hvc",
    "hev",
    "vp8",
    "vp9",
    "vp09",
    "av01",
    "mp4v",
    "mpeg2",
    "dvh",
    "dolby",
)
_AUDIO_CODEC_HINTS = (
    "mp4a",
    "ac-3",
    "ac3",
    "ec-3",
    "eac3",
    "opus",
    "vorbis",
    "flac",
    "alac",
    "mp3",
    "aac",
)


@dataclass(frozen=True)
class SniffedStream:
    """Sayfada bulunan tek bir medya adresi."""

    url: str
    kind: str = "direct"  # hls | dash | direct
    role: str = ""  # audio | video | av | ""
    score: int = 0
    source: str = "page"


@dataclass(frozen=True)
class DownloadCandidate:
    """İndirilecek adres çifti; ``audio_url`` boşsa tek akıştır."""

    url: str
    audio_url: str = ""
    kind: str = ""


@dataclass(frozen=True)
class _HlsVariant:
    url: str
    bandwidth: int = 0
    width: int = 0
    height: int = 0
    codecs: str = ""
    audio_group: str = ""
    has_video: bool = False
    has_audio: bool = False


@dataclass(frozen=True)
class _HlsAudio:
    url: str
    group: str = ""
    default: bool = False
    language: str = ""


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


def create_session(config: Any = None) -> requests.Session:
    """Çerez, proxy ve SSL ayarları uygulanmış bir HTTP oturumu oluşturur."""
    try:
        verify = bool(_config_value(config, "ssl_verify", True))
    except Exception:
        verify = True
    try:
        proxies = requests_proxies(_config_value(config, "proxy", ""))
    except Exception:
        proxies = {}
    cookie_path = cookies_file_path(_config_value(config, "cookies_file", ""))
    session = new_http_session(
        verify=verify,
        proxies=proxies,
        cookie_path=cookie_path,
        user_agent=USER_AGENT,
    )
    return session


def _decode_escapes(text: str) -> str:
    """HTML varlıklarını ve JS kaçış dizilerini URL'leri okunur hâle getirir."""
    if not text:
        return ""
    text = html_lib.unescape(str(text))
    text = text.replace("\\/", "/")

    def unicode_replace(match: re.Match) -> str:
        try:
            code = int(match.group(1), 16)
        except ValueError:
            return match.group(0)
        if 32 <= code != 127:
            return chr(code)
        return match.group(0)

    def hex_replace(match: re.Match) -> str:
        try:
            code = int(match.group(1), 16)
        except ValueError:
            return match.group(0)
        if 32 <= code < 127:
            return chr(code)
        return match.group(0)

    text = re.sub(r"\\u([0-9a-fA-F]{4})", unicode_replace, text)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", hex_replace, text)
    return text


def _clean_candidate(value: str) -> str:
    value = html_lib.unescape(str(value or "")).strip().strip("\"'`")
    value = value.strip()
    value = value.lstrip("([{")
    value = value.rstrip(".,;:!?)]}")
    if not value:
        return ""
    lower = value.lower()
    if lower.startswith(
        ("data:", "blob:", "javascript:", "mailto:", "tel:", "file:", "#", "about:")
    ):
        return ""
    if any(char in value for char in ("\n", "\r", "\t", " ")):
        return ""
    return value


def resolve_media_url(base_url: str, candidate: str) -> str:
    """Aday adresi sayfa adresine göre mutlak http(s) URL'ye çevirir."""
    raw = _clean_candidate(candidate)
    if not raw:
        return ""
    if raw.startswith("//"):
        scheme = urlsplit(base_url).scheme or "https"
        raw = f"{scheme}:{raw}"
    try:
        absolute = urljoin(base_url, raw)
        parts = urlsplit(absolute)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _kind_for_url(url: str) -> str:
    ext = url_extension(url)
    if ext == ".m3u8" or ".m3u8" in url.split("?", 1)[0].lower():
        return "hls"
    if ext == ".mpd" or ".mpd" in url.split("?", 1)[0].lower():
        return "dash"
    return "direct"


def _role_for_url(url: str, kind: str) -> str:
    path = urlsplit(url).path.lower()
    name = path.rsplit("/", 1)[-1]
    ext = url_extension(url)
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if kind in {"hls", "dash"}:
        # Manifest adlarında dosya adı ipuçları dizin adlarından daha
        # güvenilirdir: ``/video/master.m3u8`` genellikle ses+görüntü içeren
        # bir master listedir, ``/video/720.m3u8`` ise görüntü varyantıdır.
        name_audio = bool(_AUDIO_WORDS.search(name))
        name_video = bool(_VIDEO_WORDS.search(name))
        if name_audio and not name_video:
            return "audio"
        if name_video and not name_audio:
            return "video"
        if re.search(r"(master|manifest|playlist)", name) and not name_audio:
            # ``/video/master.m3u8`` birleşik master olabilir; ancak
            # ``/audio/playlist.m3u8`` gibi yalnızca ses dizinindeki genel
            # adlı listeler ses akışıdır.
            if _AUDIO_WORDS.search(path) and not _VIDEO_WORDS.search(path):
                return "audio"
            return ""
    has_audio = bool(_AUDIO_WORDS.search(path))
    has_video = bool(_VIDEO_WORDS.search(path))
    if has_audio and not has_video:
        return "audio"
    if has_video and not has_audio:
        return "video"
    if has_audio and has_video:
        return ""
    if kind in {"hls", "dash"}:
        return ""
    # Uzantısı medya olan düz dosyalar (ör. video.mp4) çoğunlukla görüntü
    # akışıdır; ses eşi varsa bunlarla eşleştirilebilir.
    if ext in {".mp4", ".webm", ".m4v", ".mov", ".mkv", ".ts"}:
        return "video"
    return ""


def _stream_score(url: str, kind: str, role: str) -> int:
    if kind == "hls":
        score = 110
    elif kind == "dash":
        score = 100
    else:
        score = 20
    try:
        parts = urlsplit(url)
        path = parts.path.lower()
        host = (parts.hostname or "").lower()
    except ValueError:
        path = url.lower()
        host = ""
    if any(hint in host for hint in _AD_HOST_HINTS):
        score -= 60
    if any(word in path for word in ("master", "manifest", "playlist")):
        score += 25
    if "index" in path:
        score += 10
    if kind in {"hls", "dash"} and not role:
        score += 10
    if _LOW_VALUE_WORDS.search(path):
        score -= 35
    return score


def _extract_raw_candidates(text: str) -> list[str]:
    raw: list[str] = []
    for match in _ABS_URL_RE.finditer(text):
        raw.append(match.group(0))
    for match in _ATTR_RE.finditer(text):
        value = next((group for group in match.groups() if group), "")
        if value:
            raw.append(value)
    for match in _URL_FUNC_RE.finditer(text):
        raw.append(match.group(1))
    for match in _QUOTED_RE.finditer(text):
        value = match.group(1) if match.group(1) is not None else match.group(2)
        if value:
            raw.append(value)
    for match in _REL_TOKEN_RE.finditer(text):
        raw.append(match.group(1))
    return raw


def sniff_text(
    text: str,
    base_url: str,
    *,
    source: str = "page",
    allow_private: bool = False,
) -> list[SniffedStream]:
    """Metinden medya adreslerini çıkarır, sınıflandırır ve puanları.

    ``allow_private`` kapalıyken (varsayılan) özel/loopback IP ve yerel ana
    makine adlarına işaret eden adresler elenir. DNS çözümü burada yapılmaz;
    gerçek ağ istekleri ``fetch_text``/``safe_get`` katmanında çözümlü
    doğrulanır.
    """
    if not text or not base_url:
        return []
    decoded = _decode_escapes(text)
    base = base_url
    base_match = _BASE_HREF_RE.search(decoded)
    if base_match:
        try:
            candidate_base = urljoin(base_url, html_lib.unescape(base_match.group(1).strip()))
            if is_http_url(candidate_base):
                base = candidate_base
        except ValueError:
            pass
    order = 0
    best: dict[str, SniffedStream] = {}
    positions: dict[str, int] = {}
    for raw in _extract_raw_candidates(decoded):
        cleaned = _clean_candidate(raw)
        if not cleaned or not _MEDIA_EXT_RE.search(cleaned):
            continue
        url = resolve_media_url(base, cleaned)
        if not url:
            continue
        if not url_allowed(url, allow_private=allow_private, resolve=False):
            continue
        # Altyazı/embed/analitik gibi medya dosyası olmayan adresleri ele.
        # (Uzantısı gerçekten medya olan reklam CDN adresleri puanlamayla
        # geri planda kalır; mevcut davranış korunur.)
        if is_junk_capture_url(url) and not _MEDIA_EXT_RE.search(
            url_extension(url)
        ):
            continue
        kind = _kind_for_url(url)
        role = _role_for_url(url, kind)
        score = _stream_score(url, kind, role)
        existing = best.get(url)
        if existing is None:
            best[url] = SniffedStream(
                url=url,
                kind=kind,
                role=role,
                score=score,
                source=source,
            )
            positions[url] = order
            order += 1
        else:
            # Aynı adres farklı bağlamlarda bulunmuş olabilir; daha yüksek
            # puanı ve dolu rol bilgisini koru.
            best[url] = SniffedStream(
                url=url,
                kind=existing.kind or kind,
                role=existing.role or role,
                score=max(existing.score, score),
                source=existing.source or source,
            )
    streams = list(best.values())
    streams.sort(key=lambda item: (-item.score, positions.get(item.url, 0)))
    return streams


def fetch_text(
    url: str,
    *,
    config: Any = None,
    referer: str = "",
    session: requests.Session | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: tuple[float, float] = (10, 25),
    accept: str = "",
) -> tuple[str, str, str]:
    """Sayfayı sınırlı boyutta indirir: ``(metin, son_adres, içerik_türü)``."""
    if not is_http_url(url):
        return "", "", ""
    allow_local = bool(_config_value(config, "allow_local_network", False))
    try:
        validate_url(url, allow_private=allow_local, resolve=True)
    except BlockedUrlError:
        return "", "", ""
    own_session = session is None
    active = session or create_session(config)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept
        or "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "tr,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    try:
        with safe_get(
            active,
            url,
            allow_private=allow_local,
            headers=headers,
            timeout=timeout,
            stream=True,
        ) as response:
            status = int(getattr(response, "status_code", 0) or 0)
            if status < 200 or status >= 300:
                return "", "", ""
            final_url = str(getattr(response, "url", "") or url)
            response_headers = getattr(response, "headers", {}) or {}
            content_type = str(response_headers.get("Content-Type") or "")
            chunks: list[bytes] = []
            total = 0
            limit = max(0, int(max_bytes or 0))
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                remaining = limit - total
                if remaining <= 0:
                    break
                piece = chunk[:remaining]
                chunks.append(piece)
                total += len(piece)
                if total >= limit:
                    break
            raw = b"".join(chunks)
            encoding = getattr(response, "encoding", None) or "utf-8"
            try:
                text = raw.decode(encoding, errors="replace")
            except (LookupError, TypeError):
                text = raw.decode("utf-8", errors="replace")
            return text, final_url, content_type
    except Exception:
        return "", "", ""
    finally:
        if own_session:
            try:
                active.close()
            except Exception:
                pass


def _resolve_any(base_url: str, value: str) -> str:
    raw = html_lib.unescape(str(value or "")).strip()
    if not raw or raw.lower().startswith(("javascript:", "about:", "data:", "blob:", "#")):
        return ""
    try:
        absolute = urljoin(base_url, raw)
    except ValueError:
        return ""
    return absolute if is_http_url(absolute) else ""


def sniff_page(
    url: str,
    *,
    config: Any = None,
    referer: str = "",
    max_bytes: int = DEFAULT_MAX_BYTES,
    follow_iframes: bool = True,
    timeout: tuple[float, float] = (10, 25),
) -> list[SniffedStream]:
    """Bir video sayfasının kaynağındaki medya bağlantılarını döner."""
    if not is_http_url(url):
        return []
    allow_local = bool(_config_value(config, "allow_local_network", False))
    if not url_allowed(url, allow_private=allow_local, resolve=False):
        return []
    # Zaten medya/manifest adresi verilmişse doğrudan aday olarak dön.
    direct_kind = _kind_for_url(url)
    if direct_kind in {"hls", "dash"} or url_extension(url) in {
        ".mp4", ".webm", ".m4v", ".mov", ".mkv", ".m4a", ".mp3", ".aac",
        ".ogg", ".oga", ".opus", ".wav", ".flac",
    }:
        role = _role_for_url(url, direct_kind)
        return [
            SniffedStream(
                url=url,
                kind=direct_kind,
                role=role,
                score=_stream_score(url, direct_kind, role),
                source="direct",
            )
        ]

    text, final_url, content_type = fetch_text(
        url,
        config=config,
        referer=referer,
        max_bytes=max_bytes,
        timeout=timeout,
    )
    if not text:
        return []
    base_url = final_url or url
    if not url_allowed(base_url, allow_private=allow_local, resolve=False):
        return []
    lowered_type = content_type.lower()
    head = text[:512].lstrip().lower()
    if "#extm3u" in head or "mpegurl" in lowered_type:
        return [
            SniffedStream(
                url=base_url,
                kind="hls",
                role="",
                score=140,
                source="page",
            )
        ]
    if "<mpd" in text[:4096].lower() or "dash+xml" in lowered_type:
        return [
            SniffedStream(
                url=base_url,
                kind="dash",
                role="",
                score=130,
                source="page",
            )
        ]
    if lowered_type.startswith("video/") or lowered_type.startswith("audio/"):
        return [
            SniffedStream(
                url=base_url,
                kind="direct",
                role="audio" if lowered_type.startswith("audio/") else "",
                score=40,
                source="page",
            )
        ]

    streams = sniff_text(
        text, base_url, source="page", allow_private=allow_local
    )
    if not streams and follow_iframes:
        seen: set[str] = {base_url}
        frame_count = 0
        for match in _IFRAME_RE.finditer(html_lib.unescape(text)):
            frame_url = _resolve_any(base_url, match.group(1))
            if not frame_url or frame_url in seen:
                continue
            if not url_allowed(frame_url, allow_private=allow_local, resolve=False):
                continue
            seen.add(frame_url)
            frame_count += 1
            if frame_count > MAX_IFRAMES:
                break
            found = sniff_page(
                frame_url,
                config=config,
                referer=base_url,
                max_bytes=max_bytes,
                follow_iframes=False,
                timeout=timeout,
            )
            if found:
                streams.extend(
                    SniffedStream(
                        url=item.url,
                        kind=item.kind,
                        role=item.role,
                        score=item.score,
                        source="iframe",
                    )
                    for item in found
                )
        if streams:
            # Çerçevelerden gelen adresleri de puan sırasına koy.
            deduped: dict[str, SniffedStream] = {}
            order: list[str] = []
            for item in streams:
                if item.url not in deduped:
                    deduped[item.url] = item
                    order.append(item.url)
                elif item.score > deduped[item.url].score:
                    deduped[item.url] = item
            streams = sorted(
                deduped.values(),
                key=lambda item: (-item.score, order.index(item.url)),
            )
    return streams


def build_download_candidates(
    streams: list[SniffedStream] | tuple[SniffedStream, ...],
    *,
    audio_only: bool = False,
    allow_private: bool = False,
) -> list[DownloadCandidate]:
    """Taranan akışları sırayla denenecek indirme adaylarına dönüştürür."""
    unique: dict[str, SniffedStream] = {}
    order: list[str] = []
    for stream in streams or []:
        if not stream or not is_http_url(stream.url):
            continue
        if not url_allowed(stream.url, allow_private=allow_private, resolve=False):
            continue
        if stream.url not in unique:
            unique[stream.url] = stream
            order.append(stream.url)
        elif stream.score > unique[stream.url].score:
            unique[stream.url] = stream
    ordered = sorted(
        unique.values(),
        key=lambda item: (-item.score, order.index(item.url)),
    )
    if not ordered:
        return []

    candidates: list[DownloadCandidate] = []
    seen: set[tuple[str, str]] = set()

    def add(url: str, audio_url: str = "", kind: str = "") -> None:
        video = str(url or "").strip()
        audio = str(audio_url or "").strip()
        if not is_http_url(video):
            return
        if not url_allowed(video, allow_private=allow_private, resolve=False):
            return
        if audio and (not is_http_url(audio) or audio == video):
            audio = ""
        if audio and not url_allowed(audio, allow_private=allow_private, resolve=False):
            audio = ""
        key = (video, audio)
        if key in seen:
            return
        seen.add(key)
        candidates.append(DownloadCandidate(url=video, audio_url=audio, kind=kind))

    if audio_only:
        audio_first = [item for item in ordered if item.role == "audio"]
        rest = [item for item in ordered if item.role != "audio"]
        for item in audio_first + rest:
            add(item.url, "", item.kind)
        return candidates

    combined = [item for item in ordered if item.role in {"", "av"}]
    videos = [item for item in ordered if item.role == "video"]
    audios = [item for item in ordered if item.role == "audio"]

    # Önce iki akışı da içerme ihtimali yüksek manifestler/dosyalar.
    for item in combined:
        add(item.url, "", item.kind)

    # Ayrı ses ve görüntü akışları varsa eşleştirip önce çift olarak dene.
    pair_videos: list[SniffedStream] = list(videos)
    for item in combined:
        if item.kind in {"hls", "dash"} and item not in pair_videos:
            pair_videos.append(item)
    if pair_videos and audios:
        for video_stream in pair_videos[:3]:
            for audio_stream in audios[:2]:
                add(video_stream.url, audio_stream.url, video_stream.kind)

    # Sonra tek başına görüntü akışlarını (ve gerekirse sesleri) dene.
    for item in videos:
        add(item.url, "", item.kind)
    for item in combined:
        # Manifestler yukarıda eklendi; burada yalnızca hiç eklenmemişse ekle.
        add(item.url, "", item.kind)
    for item in audios:
        add(item.url, "", item.kind)
    return candidates


def _parse_hls_attributes(payload: str) -> dict[str, str]:
    return {
        key.upper(): value.strip().strip('"')
        for key, value in _HLS_ATTR_RE.findall(payload or "")
    }


def _codec_flags(codecs: str) -> tuple[bool, bool]:
    value = (codecs or "").lower()
    return (
        any(hint in value for hint in _VIDEO_CODEC_HINTS),
        any(hint in value for hint in _AUDIO_CODEC_HINTS),
    )


def _resolution(value: str) -> tuple[int, int]:
    match = re.match(r"(\d+)\s*[xX]\s*(\d+)", value or "")
    if not match:
        return 0, 0
    return int(match.group(1)), int(match.group(2))


def _quality_height(quality: str) -> int:
    try:
        value = int(str(quality or "").strip().lower().replace("p", ""))
    except (TypeError, ValueError):
        return 0
    return value if value in {480, 720, 1080, 1440, 2160} else 0


def parse_hls_master(
    text: str,
    base_url: str,
    *,
    quality: str = "best",
    allow_private: bool = False,
) -> list[DownloadCandidate]:
    """HLS master listesindeki ayrı ses/görüntü parçalarını eşleştirir.

    Master listesi birleşik (ses+görüntü) yayın varyantları sunuyorsa boş liste
    döner; bu durumda tek URL'yi ffmpeg'e vermek yeterlidir. Ayrı ses
    varyantı (``#EXT-X-MEDIA:TYPE=AUDIO``) veya ses-only ``STREAM-INF`` varsa
    seçilen görüntü ve ses adresleri çift olarak döndürülür.
    """
    if not text or "#EXTM3U" not in text[:512].upper():
        return []
    lines = [line.strip() for line in text.splitlines()]
    if not any(line.upper().startswith("#EXT-X-STREAM-INF:") for line in lines):
        return []

    variants: list[_HlsVariant] = []
    media_audio: list[_HlsAudio] = []
    for index, line in enumerate(lines):
        upper = line.upper()
        if upper.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_hls_attributes(line.split(":", 1)[1])
            if attrs.get("TYPE", "").upper() != "AUDIO" or not attrs.get("URI"):
                continue
            url = resolve_media_url(base_url, attrs.get("URI", ""))
            if not url or not url_allowed(
                url, allow_private=allow_private, resolve=False
            ):
                continue
            media_audio.append(
                _HlsAudio(
                    url=url,
                    group=attrs.get("GROUP-ID", ""),
                    default=attrs.get("DEFAULT", "").upper() == "YES",
                    language=attrs.get("LANGUAGE", ""),
                )
            )
            continue
        if not upper.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs = _parse_hls_attributes(line.split(":", 1)[1])
        uri = ""
        for next_line in lines[index + 1 :]:
            if not next_line:
                continue
            if next_line.startswith("#"):
                continue
            uri = next_line
            break
        url = resolve_media_url(base_url, uri)
        if not url or not url_allowed(
            url, allow_private=allow_private, resolve=False
        ):
            continue
        width, height = _resolution(attrs.get("RESOLUTION", ""))
        codecs = attrs.get("CODECS", "")
        has_video, has_audio = _codec_flags(codecs)
        try:
            bandwidth = int(float(attrs.get("BANDWIDTH") or 0))
        except (TypeError, ValueError):
            bandwidth = 0
        variants.append(
            _HlsVariant(
                url=url,
                bandwidth=bandwidth,
                width=width,
                height=height,
                codecs=codecs,
                audio_group=attrs.get("AUDIO", ""),
                has_video=has_video or height > 0 or width > 0,
                has_audio=has_audio,
            )
        )
    if not variants:
        return []

    height_limit = _quality_height(quality)

    def select_video(options: list[_HlsVariant]) -> _HlsVariant | None:
        if not options:
            return None
        pool = options
        if height_limit:
            limited = [item for item in options if item.height and item.height <= height_limit]
            if limited:
                pool = limited
        return max(pool, key=lambda item: (item.height, item.bandwidth))

    audio_only_variants = [
        item for item in variants if item.has_audio and not item.has_video
    ]
    video_variants = [item for item in variants if item.has_video]
    if quality == "audio":
        audio_candidates: list[DownloadCandidate] = []
        audio_seen: set[str] = set()

        def add_audio(url: str) -> None:
            if (
                url
                and is_http_url(url)
                and url not in audio_seen
                and url_allowed(url, allow_private=allow_private, resolve=False)
            ):
                audio_seen.add(url)
                audio_candidates.append(
                    DownloadCandidate(url=url, audio_url="", kind="hls")
                )

        for item in sorted(
            audio_only_variants, key=lambda variant: variant.bandwidth, reverse=True
        ):
            add_audio(item.url)
        defaults = [item for item in media_audio if item.default]
        others = [item for item in media_audio if not item.default]
        for item in defaults + others:
            add_audio(item.url)
        if audio_candidates:
            return audio_candidates
    if not video_variants:
        # Ses-only master: görüntü yok; ses kalitesi dışında çift üretilemez.
        return []
    best_video = select_video(video_variants)
    if best_video is None:
        return []
    candidates: list[DownloadCandidate] = []
    seen: set[tuple[str, str]] = set()

    def add(video_url: str, audio_url: str) -> None:
        if not video_url or not audio_url or video_url == audio_url:
            return
        if not url_allowed(video_url, allow_private=allow_private, resolve=False):
            return
        if not url_allowed(audio_url, allow_private=allow_private, resolve=False):
            return
        key = (video_url, audio_url)
        if key in seen:
            return
        seen.add(key)
        candidates.append(DownloadCandidate(url=video_url, audio_url=audio_url, kind="hls"))

    if audio_only_variants:
        best_audio = max(audio_only_variants, key=lambda item: item.bandwidth)
        add(best_video.url, best_audio.url)

    if media_audio:
        group = best_video.audio_group
        grouped = [item for item in media_audio if item.group and item.group == group]
        choices = grouped or media_audio
        defaults = [item for item in choices if item.default]
        ordered_audio = defaults + [item for item in choices if item not in defaults]
        for audio in ordered_audio[:2]:
            add(best_video.url, audio.url)

    return candidates


def fetch_hls_candidates(
    url: str,
    *,
    config: Any = None,
    referer: str = "",
    quality: str = "best",
    session: requests.Session | None = None,
) -> list[DownloadCandidate]:
    """Bir HLS master adresini indirip ayrı ses/görüntü çiftlerini döner."""
    if not is_http_url(url):
        return []
    allow_local = bool(_config_value(config, "allow_local_network", False))
    text, final_url, content_type = fetch_text(
        url,
        config=config,
        referer=referer,
        session=session,
        max_bytes=1024 * 1024,
        accept="*/*",
    )
    if not text:
        return []
    lowered = content_type.lower()
    if "#EXTM3U" not in text[:512].upper() and "mpegurl" not in lowered:
        return []
    base_url = final_url or url
    if not url_allowed(base_url, allow_private=allow_local, resolve=False):
        return []
    return parse_hls_master(
        text,
        base_url,
        quality=quality,
        allow_private=allow_local,
    )


# ------------------------------------------------------------------ DASH (MPD)
def _xml_local_name(tag: Any) -> str:
    text = str(tag or "")
    if "}" in text:
        text = text.rsplit("}", 1)[-1]
    return text.lower()


def _xml_base_url(element: Any) -> str:
    for child in list(element):
        if _xml_local_name(child.tag) == "baseurl":
            return str(child.text or "").strip()
    return ""


def dash_is_drm_protected(text: str) -> bool:
    """MPD içinde ContentProtection (Widevine/PlayReady/...) var mı?"""
    if not text or "<MPD" not in text[:4096]:
        return False
    root = parse_xml_safe(text)
    if root is None:
        return False
    return any(_xml_local_name(element.tag) == "contentprotection" for element in root.iter())


def parse_dash_manifest(
    text: str,
    base_url: str,
    *,
    quality: str = "best",
    allow_private: bool = False,
) -> list[DownloadCandidate]:
    """DASH MPD manifestinden ayrı video/ses temsillerini eşleştirir.

    Yalnızca BaseURL ile doğrudan indirilebilen temsiller aday olarak döner;
    DRM korumalı (ContentProtection içeren) manifestlerde boş liste döner.
    SegmentTemplate/SegmentList kullanan karmaşık MPD'ler yt-dlp/ffmpeg
    tarafından zaten işlenir; burada amaç ayrı video+ses akışlarını
    birleştirme yolunu güçlendirmektir.
    """
    if not text or "<MPD" not in text[:4096]:
        return []
    root = parse_xml_safe(text)
    if root is None:
        return []
    if _xml_local_name(root.tag) != "mpd":
        return []
    if any(_xml_local_name(element.tag) == "contentprotection" for element in root.iter()):
        return []

    mpd_base = urljoin(base_url, _xml_base_url(root)) if _xml_base_url(root) else base_url
    representations: list[dict[str, Any]] = []

    for period in list(root):
        if _xml_local_name(period.tag) != "period":
            continue
        period_base_text = _xml_base_url(period)
        period_base = urljoin(mpd_base, period_base_text) if period_base_text else mpd_base
        for adaptation in list(period):
            if _xml_local_name(adaptation.tag) != "adaptationset":
                continue
            adaptation_attrs = {
                str(key).lower(): str(value)
                for key, value in dict(getattr(adaptation, "attrib", {}) or {}).items()
            }
            adaptation_base_text = _xml_base_url(adaptation)
            adaptation_base = (
                urljoin(period_base, adaptation_base_text)
                if adaptation_base_text
                else period_base
            )
            repr_nodes = [
                child
                for child in list(adaptation)
                if _xml_local_name(child.tag) == "representation"
            ]
            for node in repr_nodes:
                attrs = dict(adaptation_attrs)
                attrs.update(
                    {
                        str(key).lower(): str(value)
                        for key, value in dict(getattr(node, "attrib", {}) or {}).items()
                    }
                )
                rep_base_text = _xml_base_url(node)
                if not rep_base_text:
                    # Temsil düzeyinde BaseURL yoksa tek dosyalık SegmentBase
                    # olmadıkça doğrudan adres çıkarılamaz; atla.
                    continue
                url = urljoin(adaptation_base, rep_base_text)
                if not is_http_url(url):
                    continue
                if not url_allowed(url, allow_private=allow_private, resolve=False):
                    continue
                mime = (attrs.get("mimetype") or "").lower()
                content_type = (attrs.get("contenttype") or "").lower()
                codecs = attrs.get("codecs") or ""
                try:
                    width = int(float(attrs.get("width") or attrs.get("maxwidth") or 0))
                except (TypeError, ValueError):
                    width = 0
                try:
                    height = int(float(attrs.get("height") or attrs.get("maxheight") or 0))
                except (TypeError, ValueError):
                    height = 0
                try:
                    bandwidth = int(float(attrs.get("bandwidth") or 0))
                except (TypeError, ValueError):
                    bandwidth = 0
                has_video_codec, has_audio_codec = _codec_flags(codecs)
                is_video = (
                    content_type == "video"
                    or mime.startswith("video/")
                    or has_video_codec
                    or height > 0
                )
                is_audio = (
                    content_type == "audio"
                    or mime.startswith("audio/")
                    or (has_audio_codec and not is_video)
                )
                if not is_video and not is_audio:
                    # mimeType yoksa URL uzantısına düş.
                    ext = url_extension(url)
                    if ext in AUDIO_EXTENSIONS:
                        is_audio = True
                    elif ext in {".mp4", ".webm", ".m4v", ".mkv", ".mov"}:
                        is_video = True
                if not is_video and not is_audio:
                    continue
                representations.append(
                    {
                        "url": url,
                        "video": is_video,
                        "audio": is_audio or (is_video and has_audio_codec),
                        "width": width,
                        "height": height,
                        "bandwidth": bandwidth,
                        "codecs": codecs,
                    }
                )

    if not representations:
        return []
    videos = [item for item in representations if item["video"]]
    audios = [item for item in representations if item["audio"] and not item["video"]]
    candidates: list[DownloadCandidate] = []
    seen: set[tuple[str, str]] = set()

    def add(video_url: str, audio_url: str = "") -> None:
        if not is_http_url(video_url):
            return
        if not url_allowed(video_url, allow_private=allow_private, resolve=False):
            return
        audio = audio_url if is_http_url(audio_url) and audio_url != video_url else ""
        if audio and not url_allowed(audio, allow_private=allow_private, resolve=False):
            audio = ""
        key = (video_url, audio)
        if key in seen:
            return
        seen.add(key)
        candidates.append(DownloadCandidate(url=video_url, audio_url=audio, kind="dash"))

    if quality == "audio":
        for item in sorted(audios, key=lambda rep: rep["bandwidth"], reverse=True):
            add(item["url"])
        for item in sorted(
            [rep for rep in videos if rep["audio"]],
            key=lambda rep: rep["bandwidth"],
            reverse=True,
        ):
            add(item["url"])
        return candidates

    height_limit = _quality_height(quality)
    pool = videos
    if height_limit:
        limited = [item for item in videos if item["height"] and item["height"] <= height_limit]
        if limited:
            pool = limited
    best_video = max(
        pool,
        key=lambda item: (item["height"], item["bandwidth"]),
        default=None,
    )
    best_audio = max(audios, key=lambda item: item["bandwidth"], default=None)
    if best_video is not None:
        if best_audio is not None:
            add(best_video["url"], best_audio["url"])
        else:
            add(best_video["url"])
        # Yedek: diğer kalite varyantları (en fazla 2).
        for item in sorted(
            (rep for rep in videos if rep is not best_video),
            key=lambda rep: (rep["height"], rep["bandwidth"]),
            reverse=True,
        )[:2]:
            add(item["url"], best_audio["url"] if best_audio is not None else "")
    return candidates


def fetch_dash_candidates(
    url: str,
    *,
    config: Any = None,
    referer: str = "",
    quality: str = "best",
    session: requests.Session | None = None,
) -> list[DownloadCandidate]:
    """Bir DASH MPD adresini indirip ayrı video/ses çiftlerini döner."""
    if not is_http_url(url):
        return []
    allow_local = bool(_config_value(config, "allow_local_network", False))
    text, final_url, content_type = fetch_text(
        url,
        config=config,
        referer=referer,
        session=session,
        max_bytes=2 * 1024 * 1024,
        accept="*/*",
    )
    if not text:
        return []
    if "<MPD" not in text[:4096]:
        return []
    base_url = final_url or url
    if not url_allowed(base_url, allow_private=allow_local, resolve=False):
        return []
    return parse_dash_manifest(
        text,
        base_url,
        quality=quality,
        allow_private=allow_local,
    )
