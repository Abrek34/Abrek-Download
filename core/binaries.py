"""ffmpeg / ffprobe bulucu ve gömülü yedek.

Önce sistemdeki ikililer kullanılır. Sistemde ``ffmpeg`` yoksa
``imageio-ffmpeg`` paketinin getirdiği statik ffmpeg'e düşülür; böylece son
kullanıcı ffmpeg kurmasa bile ses ve görüntü birleştirme çalışır. ``ffprobe``
yoksa akış bilgisi ``ffmpeg -i`` çıktısından okunur.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - yalnızca tip denetimi için
    from .probe import MediaProbe


def _bundled_ffmpeg() -> str:
    """``imageio-ffmpeg`` paketindeki statik ffmpeg yolunu döner."""
    try:
        import imageio_ffmpeg  # type: ignore

        path = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""
    if path and os.path.isfile(path):
        return str(path)
    return ""


def find_ffmpeg() -> str:
    """Kullanılabilir ffmpeg yolunu döner; yoksa boş metin."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    return _bundled_ffmpeg()


def find_ffprobe() -> str:
    """Kullanılabilir ffprobe yolunu döner; yoksa boş metin.

    Gömülü ffmpeg paketiyle birlikte ffprobe gelmediğinden, gömülü ffmpeg
    kullanıldığında bu fonksiyon genellikle boş döner; bu durumda akış
    tespiti ``ffmpeg -i`` çıktısından yapılır.
    """
    path = shutil.which("ffprobe")
    if path:
        return path
    bundled = _bundled_ffmpeg()
    if bundled:
        directory = Path(bundled).parent
        for name in ("ffprobe", "ffprobe.exe"):
            candidate = directory / name
            if candidate.is_file():
                return str(candidate)
    return ""


def ytdlp_ffmpeg_args() -> list[str]:
    """yt-dlp'ye ffmpeg konumunu bildiren argümanlar.

    Sistemde ffmpeg yoksa gömülü ffmpeg kullanılır. Bulunamazsa boş liste
    döner; yt-dlp kendi yolunu aramaya devam eder.
    """
    path = find_ffmpeg()
    if not path:
        return []
    return ["--ffmpeg-location", path]


def _parse_ffmpeg_streams(text: str) -> "MediaProbe | None":
    """``ffmpeg -i`` çıktısındaki Stream satırlarını ayrıştırır."""
    from .probe import MediaProbe

    stream_lines = [line for line in (text or "").splitlines() if "Stream #" in line]
    if not stream_lines:
        return None
    has_video = False
    has_audio = False
    width = 0
    height = 0
    for line in stream_lines:
        lower = line.lower()
        if re.search(r":\s*video:", lower):
            if "attached pic" in lower:
                # Kapak resmi gerçek bir video akışı değildir.
                continue
            has_video = True
            match = re.search(r"(\d{2,5})x(\d{2,5})(?:[\s,\[]|$)", line)
            if match:
                stream_width = int(match.group(1))
                stream_height = int(match.group(2))
                if stream_height > height:
                    height = stream_height
                    width = stream_width
        elif re.search(r":\s*audio:", lower):
            has_audio = True
    if not has_video and not has_audio:
        return None
    return MediaProbe(
        has_video=has_video,
        has_audio=has_audio,
        width=width,
        height=height,
        heights=(height,) if height else (),
        source="ffmpeg",
    )


def _probe_with_ffmpeg_cli(path: str) -> "MediaProbe | None":
    ffmpeg = find_ffmpeg()
    if not ffmpeg or not path:
        return None
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-i", path],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # Çıktı dosyası belirtilmediği için ffmpeg sıfırdan farklı kodla çıkar;
    # önemli olan stderr'deki akış bilgisidir.
    return _parse_ffmpeg_streams(str(getattr(result, "stderr", "") or ""))


def probe_file_details(path: str) -> "MediaProbe | None":
    """Yerel bir dosyanın ses/görüntü akışlarını ffprobe ya da ffmpeg ile döner."""
    from .probe import MediaProbe

    if not path:
        return None
    ffprobe = find_ffprobe()
    if ffprobe:
        try:
            result = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,codec_name,width,height,disposition",
                    "-of",
                    "json",
                    path,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is not None and result.returncode == 0 and result.stdout.strip():
            try:
                import json

                info = json.loads(result.stdout)
            except (TypeError, ValueError):
                info = None
            if isinstance(info, dict):
                streams = info.get("streams") or []
                has_video = False
                has_audio = False
                width = 0
                height = 0
                for stream in streams:
                    if not isinstance(stream, dict):
                        continue
                    codec_type = str(stream.get("codec_type") or "").lower()
                    if codec_type == "audio":
                        has_audio = True
                    elif codec_type == "video":
                        disposition = stream.get("disposition") or {}
                        if bool(disposition.get("attached_pic")):
                            continue
                        has_video = True
                        try:
                            stream_height = int(stream.get("height") or 0)
                            stream_width = int(stream.get("width") or 0)
                        except (TypeError, ValueError):
                            stream_height = stream_width = 0
                        if stream_height > height:
                            height = stream_height
                            width = stream_width
                if streams:
                    return MediaProbe(
                        has_video=has_video,
                        has_audio=has_audio,
                        width=width,
                        height=height,
                        heights=(height,) if height else (),
                        source="ffprobe",
                    )
    return _probe_with_ffmpeg_cli(path)


def probe_file_streams(path: str) -> tuple[bool, bool] | None:
    """Yerel dosyadaki ``(video_var, ses_var)`` bilgisini döner.

    Ne ffprobe ne de ffmpeg çalıştırılabiliyorsa ``None`` döner.
    """
    probe = probe_file_details(path)
    if probe is None:
        return None
    return probe.has_video, probe.has_audio
