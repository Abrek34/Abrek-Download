"""Küçük yardımcı fonksiyonlar."""

from __future__ import annotations

import io
import json
import logging
import mimetypes
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlparse, urlsplit, urlunsplit

from .errors import is_transient

# Tarayıcı benzeri kullanıcı ajanı; bazı CDN'ler varsayılan UA'yı reddediyor.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

MEDIA_EXTENSIONS = {
    ".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".flv",
    ".mpg", ".mpeg", ".ogv", ".3gp", ".ts", ".m2ts",
}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac"}
MANIFEST_EXTENSIONS = {".m3u8", ".mpd"}
KNOWN_MEDIA_EXTENSIONS = MEDIA_EXTENSIONS | AUDIO_EXTENSIONS | MANIFEST_EXTENSIONS
_PLAYLIST_PATH = re.compile(
    r"/(?:playlists?|albums?|sets?|showcases?|series)(?:/|$)",
    re.IGNORECASE,
)
_PLAYLIST_QUERY_KEYS = {"list", "playlist", "playlist_id", "playlistid"}

MIME_EXTENSION = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "video/x-msvideo": ".avi",
    "video/mpeg": ".mpg",
    "video/ogg": ".ogv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "application/vnd.apple.mpegurl": ".m3u8",
    "application/x-mpegurl": ".m3u8",
    "application/dash+xml": ".mpd",
}

_ILLEGAL_FILENAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')
_WS = re.compile(r"\s+")


def now() -> float:
    return time.time()


def human_size(value: int | float | None) -> str:
    if value is None:
        return "—"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "—"
    if value <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} B"
    if value >= 100:
        return f"{value:.0f} {units[index]}"
    if value >= 10:
        return f"{value:.1f} {units[index]}"
    return f"{value:.2f} {units[index]}"


def human_speed(value: int | float | None) -> str:
    if not value or value <= 0:
        return "—"
    return human_size(value) + "/s"


def human_eta(seconds: int | float | None) -> str:
    if seconds is None or seconds <= 0 or seconds > 86400 * 7:
        return "—"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def human_duration(seconds: int | float | None) -> str:
    if not seconds or seconds <= 0:
        return ""
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def hostname(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def normalize_url(value: str) -> str:
    value = (value or "").strip().strip('"\'')
    if not value:
        return ""
    if value.startswith("//"):
        value = "https:" + value
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "https://" + value
    return value


def is_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def is_youtube_url(url: str) -> bool:
    """YouTube ve youtu.be bağlantılarını tanır."""
    try:
        host = (urlparse(url).hostname or "").lower().strip(".")
    except Exception:
        return False
    return (
        host == "youtu.be"
        or host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtube-nocookie.com"
        or host.endswith(".youtube-nocookie.com")
    )


def first_url_argument(values) -> str:
    """Komut satırı argümanlarından ilk açık http(s) bağlantısını seçer."""
    for value in values:
        text = str(value or "").strip().strip('"\'')
        if not re.match(r"^https?://", text, re.IGNORECASE):
            continue
        if is_http_url(text):
            return text
    return ""


def url_extension(url: str) -> str:
    try:
        path = urlparse(url).path
        ext = os.path.splitext(path)[1].lower()
        return ext
    except Exception:
        return ""


JUNK_CAPTURE_URL_RE = re.compile(
    r"/cdn-cgi/"
    r"|[/?&](?:rum|beacon|telemetry|analytics|collect|pagead|liverail)(?:[/.?&=]|$)"
    r"|/log(?:\?|$)"
    r"|/gen_204(?:\?|$)"
    r"|/api/stats(?:\?|/|$)"
    r"|/ptracking(?:\?|$)"
    r"|facebook\.com/tr(?:\?|$)",
    re.IGNORECASE,
)

# Altyazı listeleri (ör. HLS sitesindeki ``sublist_aud1.txt``) ve altyazı
# dosyaları video değildir; yakalama listesini doldurmamalıdır.
SUBTITLE_CAPTURE_PATH_RE = re.compile(
    r"(?:^|[/_.-])(?:sublist|subtitles?|captions?|vtt|srt|ass|ssa)(?:[/_.-]|$)",
    re.IGNORECASE,
)

# Oynatıcı embed sayfaları (HTML) medya dosyası değildir. Uzantısı gerçek
# medya/manifest olan adresler bu kapsamda sayılmaz.
EMBED_PAGE_PATH_RE = re.compile(r"/embed(?:/|$)", re.IGNORECASE)

JUNK_CAPTURE_HOSTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googleadservices.com",
    "googlesyndication.com",
    "scorecardresearch.com",
    "hotjar.com",
    "clarity.ms",
    "sentry.io",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "amplitude.com",
    "mc.yandex.ru",
    "mc.yandex.com",
    "nr-data.net",
    "datadoghq.com",
    "bugsnag.com",
    "newrelic.com",
    "bat.bing.com",
    "connect.facebook.net",
)


def is_junk_capture_url(url: str) -> bool:
    """Reklam, analitik, altyazı ve embed sayfası gibi video olmayan adresleri tanır."""
    text = str(url or "").strip()
    if not text:
        return False
    if JUNK_CAPTURE_URL_RE.search(text):
        return True
    try:
        parsed = urlparse(text)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
    except ValueError:
        return False
    if SUBTITLE_CAPTURE_PATH_RE.search(path):
        return True
    if EMBED_PAGE_PATH_RE.search(path) and url_extension(text) not in (
        MEDIA_EXTENSIONS | AUDIO_EXTENSIONS | MANIFEST_EXTENSIONS
    ):
        return True
    return any(host == item or host.endswith("." + item) for item in JUNK_CAPTURE_HOSTS)


def is_manifest_url(url: str) -> bool:
    return url_extension(url) in MANIFEST_EXTENSIONS


def is_media_url(url: str) -> bool:
    return url_extension(url) in MEDIA_EXTENSIONS | AUDIO_EXTENSIONS


def looks_like_playlist_url(url: str) -> bool:
    """URL'nin bir oynatma listesi/albüm sayfası olma ihtimalini söyler.

    Eski kontrol URL'de herhangi bir yerde ``playlist`` kelimesini arıyordu;
    bu, "playlist nasıl yapılır" gibi sayfalarda gereksiz yere 60 saniyelik
    yt-dlp sorgusu başlatıyordu. Burada yalnızca bilinen yol parçaları ve
    sorgu anahtarları dikkate alınır.
    """
    try:
        parsed = urlparse(url)
    except (TypeError, ValueError):
        return False
    if any(key in parse_qs(parsed.query) for key in _PLAYLIST_QUERY_KEYS):
        return True
    return bool(_PLAYLIST_PATH.search(parsed.path or ""))


def guess_kind(url: str, content_type: str | None = None) -> str:
    ct = (content_type or "").lower()
    ext = url_extension(url)
    if ext == ".m3u8" or "mpegurl" in ct:
        return "hls"
    if ext == ".mpd" or "dash+xml" in ct:
        return "dash"
    if ct.startswith("video/") or ct.startswith("audio/") or ext in MEDIA_EXTENSIONS | AUDIO_EXTENSIONS:
        return "direct"
    return "page"


def sanitize_filename(name: str, max_len: int = 180) -> str:
    name = unquote(name or "").strip()
    name = unicodedata.normalize("NFC", name)
    name = _ILLEGAL_FILENAME.sub(" ", name)
    name = _WS.sub(" ", name).strip(" .")
    if not name:
        name = "video"
    if len(name) > max_len:
        stem, ext = os.path.splitext(name)
        keep = max(1, max_len - len(ext))
        name = stem[:keep].rstrip() + ext
    return name


def parse_content_disposition(value: str | None) -> str:
    if not value:
        return ""
    # RFC 5987 filename*=UTF-8''...
    match = re.search(r"filename\*\s*=\s*([^;]+)", value, re.IGNORECASE)
    if match:
        raw = match.group(1).strip().strip('"')
        if "''" in raw:
            charset, _, encoded = raw.partition("''")
            try:
                return unquote(encoded, encoding=charset or "utf-8", errors="replace")
            except Exception:
                return unquote(encoded)
        return unquote(raw)
    match = re.search(r'filename\s*=\s*("([^"]*)"|([^;]+))', value, re.IGNORECASE)
    if match:
        raw = (match.group(2) or match.group(3) or "").strip()
        return unquote(raw)
    return ""


def filename_from_url(
    url: str,
    content_disposition: str | None = None,
    content_type: str | None = None,
    fallback_title: str = "",
) -> str:
    name = parse_content_disposition(content_disposition)
    if not name:
        try:
            name = unquote(os.path.basename(urlparse(url).path))
        except Exception:
            name = ""
    name = sanitize_filename(name) if name else ""

    ext = os.path.splitext(name)[1].lower()
    mime = (content_type or "").split(";")[0].strip().lower()
    guessed = MIME_EXTENSION.get(mime) or mimetypes.guess_extension(mime) or ""
    guessed = guessed.lower()
    if guessed not in KNOWN_MEDIA_EXTENSIONS:
        # application/octet-stream için mimetypes'in önerdiği .bin gibi
        # uzantılar video dosyasına yazılmasın.
        guessed = ""
    # URL yolunda .php, .aspx gibi medya olmayan bir uzantı varsa MIME türünden
    # doğru uzantıyı seç. Örn. video.php + video/mp4 -> video.mp4
    if ext and ext not in KNOWN_MEDIA_EXTENSIONS:
        ext = guessed
    if not ext:
        ext = guessed
    if not ext:
        # URL uzantısı yoksa veya medya dışı bir uzantıysa makul bir varsayılan seç.
        if mime.startswith("audio/"):
            ext = ".mp3"
        else:
            ext = ".mp4"

    if not name:
        base = sanitize_filename(fallback_title or "video")
    else:
        base = os.path.splitext(name)[0]
        if not base:
            base = sanitize_filename(fallback_title or "video")
    return sanitize_filename(base + ext)


def unique_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / sanitize_filename(filename)
    if not candidate.exists():
        return candidate
    stem, ext = os.path.splitext(candidate.name)
    for index in range(1, 10000):
        candidate = directory / f"{stem} ({index}){ext}"
        if not candidate.exists():
            return candidate
    return directory / f"{stem} ({int(time.time())}){ext}"


def atomic_write_json(path: Path, data, indent: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
        os.replace(temp_name, path)
    finally:
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass


def load_json(path: Path, default=None):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


_LONG_URL_RE = re.compile(r"https?://[^\s<>'\"]+")
_LONG_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_+/=%\-])([A-Za-z0-9_+/=%\-]{64,})(?![A-Za-z0-9_+/=%\-])"
)


def shorten_error_text(text: str) -> str:
    """Hata metnindeki çok uzun URL ve belirteçleri okunur biçimde kısaltır."""
    value = str(text or "")

    def shorten_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;:)]}":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        if len(raw) <= 96:
            return match.group(0)
        try:
            parts = urlsplit(raw)
            base = f"{parts.scheme}://{parts.netloc}"
            path = parts.path or ""
            if len(path) > 24:
                path = path[:21] + "…"
            short = base + path + ("?…" if parts.query else "")
        except ValueError:
            short = raw[:40] + "…"
        return short + trailing

    def shorten_token(match: re.Match[str]) -> str:
        token = match.group(1)
        return token[:10] + "…" + token[-4:]

    value = _LONG_URL_RE.sub(shorten_url, value)
    value = _LONG_TOKEN_RE.sub(shorten_token, value)
    return value


def clean_error(text: str, limit: int = 500) -> str:
    text = strip_ansi(text or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "Bilinmeyen hata"
    # yt-dlp hataları genellikle ERROR: ile başlar; son anlamlı satırı seç.
    preferred = [line for line in lines if line.startswith("ERROR:")]
    message = preferred[-1] if preferred else lines[-1]
    if message.startswith("ERROR:"):
        message = message[6:].strip()
    message = shorten_error_text(message)
    return message[:limit]


_SENSITIVE_PARAMS = {
    "token", "sig", "signature", "expires", "expire", "key", "auth", "authorization",
    "password", "passwd", "pwd", "session", "sessionid", "sid", "cookie",
    "hdnts", "hdnea", "policy", "secret", "credential", "credentials",
    "access_token", "refresh_token", "id_token", "api_key", "apikey",
    "key-pair-id", "x-amz-signature", "x-amz-credential",
    "x-amz-security-token", "x-goog-signature", "x-goog-credential",
}
_SENSITIVE_PARAM_SUFFIXES = ("_token", "_key", "_sig", "_signature", "_secret", "_password")
_SENSITIVE_HEADER_NAMES = (
    r"(?:proxy-)?(?:authorization|authenticate)"
    r"|cookie|set-cookie|x-abrek-token|x-api-key"
)
_SENSITIVE_HEADER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_?&=/.-])"
    r"([\"']?(?:" + _SENSITIVE_HEADER_NAMES + r")[\"']?\s*[:=]\s*)"
    r"[^\r\n]+"
)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>'\"\])]+")
_SENSITIVE_PATH_MARKERS = {
    "token", "tokens", "key", "keys", "auth", "authorization", "authorize",
    "sig", "signature", "secret", "secrets", "password", "passwd", "pwd",
    "session", "sessionid", "sid", "cookie", "credential", "credentials",
    "api_key", "apikey", "access_token", "refresh_token", "id_token",
    "hdnts", "hdnea", "jwt", "m3u",
}
_PATH_KV_RE = re.compile(
    r"(?i)((?:^|[&;])(?:token|tokens|key|keys|auth|authorization|sig|signature|"
    r"secret|secrets|password|passwd|pwd|session|sessionid|sid|cookie|hdnts|"
    r"hdnea|policy|credential|credentials|access_token|refresh_token|id_token|"
    r"api_key|apikey)=)([^/;&?#]+)"
)
_OPAQUE_PATH_RE = re.compile(r"^[A-Za-z0-9_~+\-]+$")


def _is_sensitive_param(name: str) -> bool:
    key = str(name or "").strip().lower()
    return key in _SENSITIVE_PARAMS or key.endswith(_SENSITIVE_PARAM_SUFFIXES)


def _redact_path_tokens(path: str) -> str:
    if not path:
        return path
    segments = str(path).split("/")
    output: list[str] = []
    redact_next = False
    for segment in segments:
        if not segment:
            output.append(segment)
            continue
        decoded = unquote(segment)
        lowered = decoded.strip().lower()
        if redact_next:
            output.append("***")
            redact_next = False
            continue
        if lowered in _SENSITIVE_PATH_MARKERS:
            output.append(segment)
            redact_next = True
            continue
        cleaned = _PATH_KV_RE.sub(lambda match: match.group(1) + "***", segment)
        if cleaned != segment:
            output.append(cleaned)
            continue
        # Uzun, rastgele görünümlü yol belirteçlerini (ör. /m3u/<id> veya
        # imzalı segment adları) maskele; normal dosya adlarını koru.
        if "." not in decoded and _OPAQUE_PATH_RE.fullmatch(decoded):
            has_letter = any(ch.isalpha() for ch in decoded)
            has_digit = any(ch.isdigit() for ch in decoded)
            if (len(decoded) >= 24 and has_letter and has_digit) or len(decoded) >= 32:
                output.append("***")
                continue
        output.append(segment)
    return "/".join(output)


def redact_url(url: str, max_length: int = 0) -> str:
    """URL içindeki kullanıcı bilgisi, yol belirteçleri ve hassas parametreleri maskeler.

    İmzalı CDN bağlantıları (token, sig, expires, hdnts...), oturum çerezleri,
    proxy kimlik bilgileri ve yol içindeki belirteçler günlüklere düz metin
    olarak yazılmamalıdır.
    """
    text = str(url or "").strip()
    try:
        parts = urlsplit(text)
        netloc = parts.netloc
        if parts.username is not None or parts.password is not None:
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = ""
            try:
                port = f":{parts.port}" if parts.port else ""
            except ValueError:
                port = ""
            netloc = f"***@{host}{port}" if netloc else netloc
            parts = parts._replace(netloc=netloc)
        path = _redact_path_tokens(parts.path)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if pairs and any(_is_sensitive_param(key) for key, _value in pairs):
            redacted = [
                (key, "***" if _is_sensitive_param(key) else value)
                for key, value in pairs
            ]
            query = urlencode(redacted, doseq=True, safe="*")
        else:
            query = parts.query
        result = urlunsplit((parts.scheme, netloc, path, query, ""))
    except ValueError:
        result = text
    if max_length and len(result) > max_length:
        result = result[: max(0, max_length - 1)] + "…"
    return result


def redact_text(text: str, max_length: int = 0) -> str:
    """Serbest metin içindeki URL'leri ve hassas başlıkları maskeler."""
    value = str(text or "")
    value = _URL_IN_TEXT_RE.sub(lambda match: redact_url(match.group(0)), value)
    # Satır başındaki ve satır içindeki (ör. başlık sözlüğü/istisna metni)
    # hassas başlık değerlerini maskele.
    value = _SENSITIVE_HEADER_RE.sub(lambda match: match.group(1) + "***", value)
    if max_length and len(value) > max_length:
        value = value[:max_length]
    return value


_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg", ".avif", ".ico", ".tiff"}
_DOCUMENT_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md",
    ".epub", ".zip", ".rar", ".7z", ".tar", ".gz", ".srt", ".vtt", ".ass",
}


def media_category(path_or_url: str | Path) -> str:
    """Dosyayı türüne göre klasör adına eşler (Video, Audio, Images, ...)."""
    text = str(path_or_url or "")
    ext = url_extension(text) or os.path.splitext(text)[1].lower()
    ext = ext.lower()
    if ext in MEDIA_EXTENSIONS:
        return "Video"
    if ext in AUDIO_EXTENSIONS:
        return "Audio"
    if ext in _IMAGE_EXTENSIONS:
        return "Images"
    if ext in _DOCUMENT_EXTENSIONS:
        return "Documents"
    return "Other"


def parse_eta_text(value: str | None) -> int:
    if not value:
        return 0
    value = value.strip()
    if not value or value.upper() in {"NA", "N/A", "UNKNOWN", "—"}:
        return 0
    parts = value.split(":")
    try:
        parts = [int(float(p)) for p in parts]
    except ValueError:
        return 0
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 1:
        return parts[0]
    return 0


def parse_number(value: str | None) -> int:
    if value is None:
        return 0
    value = value.strip()
    if not value or value.upper() in {"NA", "N/A", "NONE", "UNKNOWN"}:
        return 0
    try:
        return int(float(value))
    except ValueError:
        return 0


def parse_percent(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return max(0.0, min(100.0, float(value.strip().replace("%", ""))))
    except ValueError:
        return 0.0


def parse_speed(value: str | None) -> float:
    if not value:
        return 0.0
    text = value.strip().replace(",", ".")
    if not text or "unknown" in text.lower() or text in {"—", "NA", "N/A"}:
        return 0.0
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B)(?:/s)?", text, re.IGNORECASE)
    if not match:
        return 0.0
    amount = float(match.group(1))
    unit = match.group(2).lower()
    factors = {
        "b": 1,
        "kb": 1024,
        "kib": 1024,
        "mb": 1024 ** 2,
        "mib": 1024 ** 2,
        "gb": 1024 ** 3,
        "gib": 1024 ** 3,
        "tb": 1024 ** 4,
        "tib": 1024 ** 4,
        "pb": 1024 ** 5,
        "pib": 1024 ** 5,
    }
    return amount * factors.get(unit, 0)


def parse_retry_after(value: str | None, default: int = 0) -> int:
    """HTTP ``Retry-After`` başlığını saniyeye çevirir.

    Hem ``120`` gibi saniye hem de ``Wed, 21 Oct 2015 07:28:00 GMT`` gibi
    HTTP tarihi biçimini destekler. Geçersiz değerde ``default`` döner.
    """
    if not value:
        return max(0, int(default))
    text = str(value).strip()
    try:
        return max(0, int(float(text)))
    except (TypeError, ValueError):
        pass
    try:
        moment = parsedate_to_datetime(text)
        if moment is None:
            return max(0, int(default))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0, int((moment - datetime.now(timezone.utc)).total_seconds()))
    except Exception:
        return max(0, int(default))


def free_space(path: str | Path) -> int:
    """Yolun bulunduğu dosya sistemindeki boş bayt miktarı.

    Yol henüz yoksa en yakın var olan üst dizin kullanılır. Disk bilgisi
    okunamazsa 0 döner; çağıran taraf 0'ı "bilinmiyor" olarak yorumlamalıdır.
    """
    candidate = Path(path)
    for _ in range(12):
        try:
            return int(shutil.disk_usage(str(candidate)).free)
        except FileNotFoundError:
            if candidate.parent == candidate:
                return 0
            candidate = candidate.parent
        except OSError:
            return 0
    return 0


def is_transient_error(value: BaseException | str | None) -> bool:
    """Hatanın geçici olup olmadığını tipli bilgiye göre söyler.

    ``DownloadError`` nesnelerinde ``kind`` alanı doğrudan kullanılır. Düz
    metinler ise yalnızca dış araç çıktıları için geri uyumluluk amacıyla
    deterministik bir eşlemeyle sınıflandırılır.
    """
    return is_transient(value)


def parse_xml_safe(text: str):
    """DTD/ENTITY bildirimlerini reddederek XML kök öğesini döner.

    MPD gibi dış kaynaklı XML belgelerinde varlık genişletme saldırıları
    (``billion laughs``) ve dış varlık tanımları kabul edilmez. Geçersiz veya
    reddedilen belgelerde ``None`` döner.
    """
    if not text:
        return None
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        return None
    from xml.etree import ElementTree

    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None


def diagnose_error(error: str, log_tail: str = "") -> str:
    """Hata metnine göre kullanıcıya yönelik kısa bir öneri döner."""
    from .binaries import find_ffmpeg
    from .i18n import t

    text = (error or "").lower() + "\n" + (log_tail or "").lower()
    if "403" in text or "forbidden" in text:
        return t("diagnose.403")
    if "ffmpeg" in text:
        # Yedek indirme denemeleri hata metninde sıkça "FFmpeg" geçirir;
        # ffmpeg kurulu olduğu hâlde kullanıcıya "ffmpeg eksik" demek yanlış
        # yönlendirir. Yalnızca gerçekten eksikse ya da açıkça kurulum
        # gerektiği belirtiliyorsa ffmpeg önerisini göster.
        ffmpeg_missing = not find_ffmpeg()
        explicitly_required = any(
            phrase in text
            for phrase in (
                "ffmpeg bulunamadı",
                "ffmpeg not found",
                "ffmpeg gerekli",
                "ffmpeg is required",
                "ffmpeg başlatılamadı",
            )
        )
        if ffmpeg_missing or explicitly_required:
            return t("diagnose.ffmpeg")
    if "404" in text or "not found" in text:
        return t("diagnose.404")
    if "429" in text or "too many" in text:
        return t("diagnose.429")
    if "drm" in text or "encrypted" in text:
        return t("diagnose.drm")
    if "disk" in text or "no space" in text or "enospc" in text:
        return t("diagnose.disk")
    if "network" in text or "connection" in text or "timeout" in text:
        return t("diagnose.network")
    if "private" in text or "login" in text:
        return t("diagnose.private")
    return t("diagnose.generic")

def file_size(path: str | Path | None) -> int:
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


def open_in_file_manager(path: str | Path) -> None:
    import subprocess

    path = str(path)
    if os.path.isfile(path):
        subprocess.Popen(["xdg-open", os.path.dirname(path) or "."])
    else:
        Path(path).mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", path])


def open_path(path: str | Path) -> None:
    import subprocess

    subprocess.Popen(["xdg-open", str(path)])


def normalize_proxy(proxy: str | None) -> str:
    """Proxy adresini şema içerecek biçime getirir.

    Kullanıcı ``127.0.0.1:1080`` gibi şemasız bir adres yazabilir. ``requests``
    ve ``yt-dlp`` için geçerli olması adına varsayılan olarak ``http://``
    eklenir; ``socks5://`` gibi şemalar olduğu gibi korunur.
    """
    value = str(proxy or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    return value


def requests_proxies(proxy: str | None) -> dict[str, str]:
    """``requests`` oturumları için proxy sözlüğü; boşsa boş sözlük döner."""
    value = normalize_proxy(proxy)
    if not value:
        return {}
    return {"http": value, "https": value}


MAX_COOKIE_FILE_BYTES = 8 * 1024 * 1024
_cookie_warning_lock = threading.Lock()
_warned_cookie_files: set[tuple[int, int]] = set()
_cookie_log = logging.getLogger("videoavci.utils")


def _warn_public_cookie_file(info: os.stat_result) -> None:
    """Dünya tarafından okunabilir çerez dosyası için yol değeri sızdırmayan uyarı."""
    try:
        if not info.st_mode & 0o004:
            return
        key = (int(info.st_dev), int(info.st_ino))
    except (AttributeError, OSError, ValueError):
        return
    with _cookie_warning_lock:
        if key in _warned_cookie_files:
            return
        _warned_cookie_files.add(key)
    try:
        mode = stat.S_IMODE(info.st_mode)
        _cookie_log.warning(
            "Çerez dosyası diğer kullanıcılar tarafından okunabilir "
            "(izin: 0%o); chmod 600 önerilir.",
            mode,
        )
    except Exception:
        pass


def _cookie_file_stat_ok(info: os.stat_result) -> bool:
    """Çerez dosyasının güvenli ve makul boyutta olduğunu doğrular."""
    try:
        if not stat.S_ISREG(info.st_mode):
            return False
        if info.st_size <= 0 or info.st_size > MAX_COOKIE_FILE_BYTES:
            return False
        # Grup/diğer kullanıcılar tarafından yazılabilir dosyaya güvenilmez.
        if info.st_mode & 0o022:
            return False
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            if info.st_uid != os.geteuid():
                return False
    except (AttributeError, OSError):
        return False
    return True


def cookies_file_path(value: str | None) -> str:
    """Geçerli ve güvenli bir Netscape ``cookies.txt`` yolu döner; yoksa boş dize.

    Dosya yoksa, sembolik bağlantıysa, düzenli dosya değilse, çok büyükse,
    sahibi/izinleri güvenli değilse veya okunamıyorsa sessizce yok sayılır;
    böylece ayarlarda kalmış eski bir yol indirmeleri bozmaz.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        path = Path(text).expanduser()
        info = os.lstat(path)
    except (OSError, RuntimeError, ValueError):
        return ""
    if not _cookie_file_stat_ok(info):
        return ""
    if not os.access(path, os.R_OK):
        return ""
    _warn_public_cookie_file(info)
    return str(path)


def read_cookie_file(path: str | os.PathLike[str]) -> bytes:
    """Çerez dosyasını TOCTOU ve sembolik bağlantıya karşı doğrulayarak okur."""
    if not path:
        return b""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return b""
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            return b""
        if not _cookie_file_stat_ok(info):
            return b""
        _warn_public_cookie_file(info)
        chunks: list[bytes] = []
        total = 0
        limit = MAX_COOKIE_FILE_BYTES
        while True:
            try:
                chunk = os.read(fd, 64 * 1024)
            except OSError:
                return b""
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                return b""
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def safe_cookie_policy():
    """Host-only çerezlerin alt alan adlarına sızmasını engelleyen politika."""
    from http.cookiejar import DefaultCookiePolicy

    return DefaultCookiePolicy(
        strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain,
    )


def load_cookie_jar(path: str | os.PathLike[str] | None):
    """Netscape çerez dosyasını güvenli ve sıkı politikayla yükler.

    Bozuk, boş veya güvensiz dosyalarda sessizce ``None`` döner. Host-only
    çerezlerin (``domain_specified=False``) alt alan adlarına gönderilmesini
    engellemek için politika açıkça ``DomainStrictNonDomain`` olarak ayarlanır.
    """
    if not path:
        return None
    data = read_cookie_file(path)
    if not data:
        return None
    from http.cookiejar import MozillaCookieJar

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("latin-1")
        except UnicodeDecodeError:
            return None
    jar = MozillaCookieJar(policy=safe_cookie_policy())
    try:
        import warnings

        with warnings.catch_warnings():
            # Bozuk kullanıcı dosyalarında cookiejar uyarı spam'ini önle.
            warnings.simplefilter("ignore")
            # ``load()`` dosyayı yeniden açıp TOCTOU'ya yol açacağı için güvenli
            # okunan içerik doğrudan ayrıştırıcıya verilir.
            jar._really_load(io.StringIO(text), str(path), True, True)
    except (OSError, ValueError, KeyError, IndexError, UnicodeError):
        return None
    return jar


_STRICT_SESSION_CLASS = None


def _strict_session_class():
    """``requests.Session`` tabanlı sıkı çerez başlığı oturum sınıfı."""
    global _STRICT_SESSION_CLASS
    if _STRICT_SESSION_CLASS is not None:
        return _STRICT_SESSION_CLASS
    import requests
    from requests.cookies import get_cookie_header

    class StrictCookieSession(requests.Session):
        """Her istekte ve yönlendirmede çerez başlığını sıkı politikayla kurar.

        ``requests.Session.prepare_request`` oturum çerezlerini geçici bir
        ``RequestsCookieJar`` içine kopyalarken politikayı kaybediyor; bu da
        host-only çerezlerin alt alan adlarına sızmasına neden oluyor.
        """

        def _rebuild_strict_cookie_header(self, prepared) -> None:
            try:
                prepared.headers.pop("Cookie", None)
                header = get_cookie_header(self.cookies, prepared)
            except Exception:
                return
            if header:
                prepared.headers["Cookie"] = header

        def prepare_request(self, request):  # type: ignore[override]
            prepared = super().prepare_request(request)
            self._rebuild_strict_cookie_header(prepared)
            return prepared

        def rebuild_proxies(self, prepared_request, proxies):  # type: ignore[override]
            result = super().rebuild_proxies(prepared_request, proxies)
            # ``resolve_redirects`` her yönlendirmede Cookie başlığını silip
            # yeniden üretir; ardından bu kanca çağrılır.
            self._rebuild_strict_cookie_header(prepared_request)
            return result

    _STRICT_SESSION_CLASS = StrictCookieSession
    return _STRICT_SESSION_CLASS


def new_http_session(
    *,
    verify: bool = True,
    proxies: dict[str, str] | None = None,
    cookie_path: str | None = None,
    user_agent: str | None = USER_AGENT,
) -> Any:
    """Proxy, SSL ve sıkı çerez politikası uygulanmış HTTP oturumu oluşturur.

    ``requests`` yalnızca burada tembel olarak içe aktarılır; böylece yardımcı
    modül üçüncü taraf paketler olmadan da içe aktarılabilir.
    """
    import requests
    from requests.cookies import RequestsCookieJar

    session = _strict_session_class()()
    session.cookies = RequestsCookieJar(policy=safe_cookie_policy())
    session.verify = bool(verify)
    if user_agent:
        session.headers.update({"User-Agent": str(user_agent)})
    if proxies:
        session.proxies.update(proxies)
    if cookie_path:
        jar = load_cookie_jar(cookie_path)
        if jar is not None:
            for cookie in jar:
                session.cookies.set_cookie(cookie)
    # requests türünü çağıranlara sezdirmeden döndür (isinstance kontrolleri
    # için gerçek sınıf kullanılır).
    assert issubclass(type(session), requests.Session)
    return session
