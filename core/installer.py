"""Kurulum arayüzü için ortam algılama yardımcıları.

Kurulum mantığının tek kaynağı ``install.sh`` dosyasıdır. Bu modül yalnızca
ortamı denetler, eksikleri listeler ve arayüzün çalıştıracağı komutları üretir.
"""

from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from .binaries import find_ffmpeg, find_ffprobe
from .config import API_HOST, API_PORT, PROJECT_DIR, VERSION
from .firefox_ready import find_geckodriver

DESKTOP_FILE_NAME = "Abrek Download.desktop"
MENU_FILE_NAME = "videoavci.desktop"
ICON_FILE_NAME = "videoavci.png"
JS_RUNTIMES = ("deno", "node", "bun", "qjs", "quickjs")

# Çalışma zamanı için gerekli Python modülleri (requirements.txt ve deps.sh ile
# aynı liste tutulmalıdır).
REQUIRED_PYTHON_MODULES = (
    "yt_dlp",
    "requests",
    "socks",
    "imageio_ffmpeg",
    "PIL",
    "pystray",
    "six",
    "Xlib",
    "brotli",
    "mutagen",
    "Cryptodome",
    "websockets",
    "yt_dlp_ejs",
)

# Sistem araçları ve dağıtım paketi adları. install.sh içindeki
# system_package_for bu tabloyla aynı olmalıdır.
SYSTEM_TOOL_PACKAGES: dict[str, dict[str, str]] = {
    "curl": {
        "pacman": "curl",
        "apt-get": "curl",
        "dnf": "curl",
        "zypper": "curl",
    },
    "ca_certificates": {
        "pacman": "ca-certificates",
        "apt-get": "ca-certificates",
        "dnf": "ca-certificates",
        "zypper": "ca-certificates",
    },
    "xdg_utils": {
        "pacman": "xdg-utils",
        "apt-get": "xdg-utils",
        "dnf": "xdg-utils",
        "zypper": "xdg-utils",
    },
    "xdg_user_dirs": {
        "pacman": "xdg-user-dirs",
        "apt-get": "xdg-user-dirs",
        "dnf": "xdg-user-dirs",
        "zypper": "xdg-user-dirs",
    },
    "notify": {
        "pacman": "libnotify",
        "apt-get": "libnotify-bin",
        "dnf": "libnotify",
        "zypper": "libnotify-tools",
    },
    "gio": {
        "pacman": "python-gobject",
        "apt-get": "python3-gi",
        "dnf": "python3-gobject",
        "zypper": "python3-gobject",
    },
}
SYSTEM_TOOL_ORDER = (
    "curl",
    "ca_certificates",
    "xdg_utils",
    "xdg_user_dirs",
    "notify",
    "gio",
)
SYSTEM_TOOL_LABELS = {
    "curl": "curl",
    "ca_certificates": "CA sertifikaları",
    "xdg_utils": "xdg-utils (xdg-open)",
    "xdg_user_dirs": "xdg-user-dirs",
    "notify": "libnotify (notify-send)",
    "gio": "PyGObject (Gio)",
}


@dataclass(frozen=True)
class Check:
    """Tek bir ortam denetiminin sonucu."""

    key: str
    status: str  # ok | warn | missing | off
    detail: str = ""
    optional: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def desktop_dir() -> Path:
    configured = os.environ.get("XDG_DESKTOP_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    if shutil.which("xdg-user-dir"):
        try:
            result = subprocess.run(
                ["xdg-user-dir", "DESKTOP"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            value = (result.stdout or "").strip()
            if value:
                return Path(value).expanduser()
        except Exception:
            pass
    return Path.home() / "Desktop"


def menu_entry_path() -> Path:
    return data_home() / "applications" / MENU_FILE_NAME


def desktop_shortcut_path() -> Path:
    return desktop_dir() / DESKTOP_FILE_NAME


def _run(
    command: list[str],
    timeout: float = 10.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    run_env = dict(os.environ if env is None else env)
    run_env["LC_ALL"] = "C"
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=run_env,
    )


def _system_tkinter_detail() -> tuple[bool, str]:
    """Yerel Tk yedeği olmadan sistem Tkinter'ının çalışıp çalışmadığını döner.

    ``~/.local/opt/tk`` gibi bir yedek ``LD_LIBRARY_PATH`` ile kullanılıyor
    olabilir; bu durum sistemdeki ``tk`` paketinin kurulu olduğu anlamına
    gelmez. Kurulumun eksik paketi gerçekten kurması için temiz ortamda
    denetim yapılır.
    """
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LD_LIBRARY_PATH", "TK_LIBRARY"}
    }
    try:
        result = _run(
            [sys.executable, "-c", "import tkinter; print(tkinter.TkVersion)"],
            timeout=15,
            env=clean_env,
        )
    except Exception:
        return False, ""
    if result.returncode != 0:
        return False, ""
    version = _first_line(result.stdout)
    return (True, f"Tk {version}") if version else (False, "")


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _binary_version(path: str, args: tuple[str, ...] = ("--version",)) -> str:
    if not path:
        return ""
    try:
        result = _run([path, *args], timeout=8)
    except Exception:
        return ""
    return _first_line(result.stdout or result.stderr)


def _command_version(name: str, args: tuple[str, ...] = ("--version",)) -> str:
    return _binary_version(shutil.which(name) or "", args)


def entry_points_to_project(path: Path, project_dir: Path = PROJECT_DIR) -> bool:
    """Masaüstü dosyasındaki Exec satırı bu projeye mi işaret ediyor?"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for line in text.splitlines():
        if not line.startswith("Exec="):
            continue
        value = line[5:].strip()
        try:
            parts = shlex.split(value)
        except ValueError:
            parts = [value.strip('"')]
        if not parts:
            return False
        try:
            target = Path(parts[0]).expanduser().resolve()
            expected = (project_dir / "baslat.sh").resolve()
        except OSError:
            return False
        return target == expected
    return False


def package_manager() -> str:
    for name in ("pacman", "apt-get", "dnf", "zypper"):
        if shutil.which(name):
            return name
    return ""


def _ca_certificates_available() -> bool:
    """Sistem CA sertifika demetinin bulunup bulunmadığını döner."""
    candidates: list[str] = [os.environ.get("SSL_CERT_FILE", "").strip()]
    try:
        import ssl

        candidates.append(ssl.get_default_verify_paths().cafile or "")
    except Exception:
        pass
    candidates.extend(
        (
            "/etc/ssl/cert.pem",
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/ssl/ca-bundle.pem",
            "/var/lib/ca-certificates/ca-bundle.pem",
        )
    )
    return any(candidate and Path(candidate).is_file() for candidate in candidates)


def _gio_available() -> bool:
    """PyGObject üzerinden Gio/GLib (yerel tepsi köprüsü) kullanılabiliyor mu?"""
    code = (
        "import gi\n"
        "gi.require_version('Gio', '2.0')\n"
        "from gi.repository import Gio\n"
    )
    try:
        result = _run([sys.executable, "-c", code], timeout=10)
    except Exception:
        return False
    return result.returncode == 0


def _system_tools_status() -> tuple[Check, set[str]]:
    """Kurulum için gerekli sistem araçlarını denetler."""
    available = {
        "curl": bool(shutil.which("curl")),
        "ca_certificates": _ca_certificates_available(),
        "xdg_utils": bool(shutil.which("xdg-open")),
        "xdg_user_dirs": bool(shutil.which("xdg-user-dir")),
        "notify": bool(shutil.which("notify-send")),
        "gio": _gio_available(),
    }
    missing = [key for key in SYSTEM_TOOL_ORDER if not available[key]]
    if not missing:
        return (
            Check(
                "system_tools",
                "ok",
                "curl • CA sertifikaları • xdg-utils/xdg-user-dirs • libnotify • PyGObject/Gio",
            ),
            set(),
        )
    detail = "Eksik: " + ", ".join(SYSTEM_TOOL_LABELS[key] for key in missing)
    return Check("system_tools", "missing", detail), set(missing)


def _package_names(
    missing_ffmpeg: bool,
    missing_tk: bool,
    missing_js: bool,
    *,
    missing_python: bool = False,
    missing_venv: bool = False,
    missing_tools: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Eksik sistem bileşenleri için dağıtım paket adlarını döner.

    JavaScript çalışma zamanı (deno/node) sistem paket yöneticisi yerine
    kullanıcı düzeyinde kurulur; böylece aynalık (mirror) 404 sorunları
    kurulumu engellemez.
    """
    del missing_js
    manager = package_manager()
    names: list[str] = []

    def add(name: str) -> None:
        if name and name not in names:
            names.append(name)

    if manager == "pacman":
        if missing_python or missing_venv:
            add("python")
        if missing_ffmpeg:
            add("ffmpeg")
        if missing_tk:
            add("tk")
    elif manager == "apt-get":
        if missing_python:
            add("python3")
        if missing_venv:
            add("python3-venv")
        if missing_ffmpeg:
            add("ffmpeg")
        if missing_tk:
            add("python3-tk")
    elif manager == "dnf":
        if missing_python:
            add("python3")
        if missing_venv:
            add("python3-pip")
        if missing_ffmpeg:
            add("ffmpeg")
        if missing_tk:
            add("python3-tkinter")
    elif manager == "zypper":
        if missing_python:
            add("python3")
        if missing_venv:
            add("python3-pip")
        if missing_ffmpeg:
            add("ffmpeg")
        if missing_tk:
            add("python3-tk")
    for tool in SYSTEM_TOOL_ORDER:
        if tool in missing_tools:
            add(SYSTEM_TOOL_PACKAGES.get(tool, {}).get(manager, ""))
    return names


def js_runtime_install_command(project_dir: Path = PROJECT_DIR) -> list[str]:
    """Deno'yu güvenli kurulum betiğiyle (install.sh --prepare) hazırlar.

    Eski ``curl | sh`` akışı kaldırıldı; indirme, SHA-256 doğrulaması ve
    arşiv sınırları ``install.sh`` içindeki deno kurulumunda yapılır.
    """
    return ["bash", str(Path(project_dir) / "install.sh"), "--prepare"]


def system_install_command(packages: list[str]) -> list[str]:
    """Yetki yükseltmeli paket kurulum komutu; kullanılamıyorsa boş liste."""
    if not packages:
        return []
    manager = package_manager()
    if not manager or not shutil.which("pkexec"):
        return []
    if manager == "pacman":
        return ["pkexec", "pacman", "-S", "--needed", "--noconfirm", *packages]
    if manager == "apt-get":
        return [
            "pkexec",
            "env",
            "DEBIAN_FRONTEND=noninteractive",
            "apt-get",
            "install",
            "-y",
            *packages,
        ]
    if manager == "dnf":
        return ["pkexec", "dnf", "install", "-y", *packages]
    if manager == "zypper":
        return ["pkexec", "zypper", "--non-interactive", "install", *packages]
    return []


def install_script_args(
    menu: bool,
    desktop: bool,
    prepare: bool,
    uninstall: bool = False,
    project_dir: Path = PROJECT_DIR,
) -> list[str]:
    command = ["bash", str(project_dir / "install.sh")]
    if uninstall:
        return command + ["--uninstall"]
    if menu:
        command.append("--menu")
    if desktop:
        command.append("--desktop")
    if prepare:
        command.append("--prepare")
    return command


def manual_install_command(packages: list[str]) -> str:
    """Kullanıcıya gösterilecek yetki yükseltmeli kurulum komutu."""
    if not packages:
        return ""
    manager = package_manager()
    joined = " ".join(packages)
    if manager == "pacman":
        return f"sudo pacman -S --needed {joined}"
    if manager == "apt-get":
        return f"sudo apt-get install -y {joined}"
    if manager == "dnf":
        return f"sudo dnf install -y {joined}"
    if manager == "zypper":
        return f"sudo zypper install {joined}"
    return joined


def launch_command(project_dir: Path = PROJECT_DIR) -> list[str]:
    return ["bash", str(project_dir / "baslat.sh")]


def update_command(project_dir: Path = PROJECT_DIR) -> list[str]:
    """Tek adımda güncelleme komutu: git pull + bağımlılık/yt-dlp güncelleme.

    Proje git deposu değilse ``guncelle.sh`` tek başına yeterlidir; git adımı
    ``|| true`` ile hata vermeden atlanır.
    """
    project_dir = Path(project_dir)
    git = shutil.which("git")
    steps: list[str] = []
    if git and (project_dir / ".git").exists():
        steps.append(
            f"{shlex.quote(git)} -C {shlex.quote(str(project_dir))} pull --ff-only"
        )
    steps.append(f"bash {shlex.quote(str(project_dir / 'guncelle.sh'))}")
    # Tek bir kabuk süreci çalıştır; böylece GUI çıktıyı tek komut olarak okur
    # ve git adımı ile bağımlılık güncellemesi sırayla uygulanır.
    return ["bash", "-lc", " && ".join(steps)]


def is_app_running(host: str = API_HOST, port: int = API_PORT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _venv_details(project_dir: Path) -> tuple[Check, Check]:
    venv_python = project_dir / ".venv" / "bin" / "python"
    if not venv_python.exists():
        return (
            Check("venv", "missing", "Sanal ortam yok"),
            Check(
                "packages",
                "missing",
                "yt-dlp[default], requests[socks], imageio-ffmpeg, pystray veya Pillow kurulu değil",
            ),
        )
    code = (
        "import importlib.util, json, sys\n"
        f"required = {REQUIRED_PYTHON_MODULES!r}\n"
        "missing = [name for name in required if importlib.util.find_spec(name) is None]\n"
        "if missing:\n"
        "    print(json.dumps({'missing': missing}))\n"
        "    raise SystemExit(1)\n"
        "import requests, yt_dlp, imageio_ffmpeg\n"
        "print(json.dumps({'python': sys.version.split()[0], "
        "'yt_dlp': yt_dlp.version.__version__, 'requests': requests.__version__, "
        "'imageio_ffmpeg': getattr(imageio_ffmpeg, '__version__', '?')}))\n"
    )
    try:
        result = _run([str(venv_python), "-c", code], timeout=20)
    except Exception as exc:
        return (
            Check("venv", "missing", f"Çalıştırılamadı: {exc}"),
            Check("packages", "missing", "Bağımlılıklar denetlenemedi"),
        )
    if result.returncode != 0:
        missing: list[str] = []
        try:
            payload = json.loads((result.stdout or "").strip() or "{}")
            missing = list(payload.get("missing") or [])
        except (ValueError, TypeError, AttributeError):
            missing = []
        detail = (
            "Eksik Python paketleri: " + ", ".join(missing)
            if missing
            else "yt-dlp, requests, imageio-ffmpeg, pystray veya Pillow eksik"
        )
        return (
            Check("venv", "ok", "Python ortamı hazır"),
            Check("packages", "missing", detail),
        )
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError):
        return (
            Check("venv", "ok", "Python ortamı hazır"),
            Check("packages", "missing", "Bağımlılık sürümleri okunamadı"),
        )
    return (
        Check("venv", "ok", f"Python {data.get('python', '?')}"),
        Check(
            "packages",
            "ok",
            (
                f"yt-dlp {data.get('yt_dlp', '?')} • requests {data.get('requests', '?')} "
                f"• imageio-ffmpeg {data.get('imageio_ffmpeg', '?')} • pystray/Pillow"
            ),
        ),
    )


def detect_all(project_dir: Path = PROJECT_DIR) -> dict:
    """Arayüzün gösterdiği tüm denetimleri ve kurulum önerilerini döndürür."""
    checks: dict[str, Check] = {}

    python_ok = sys.version_info >= (3, 11)
    checks["python"] = Check(
        "python",
        "ok" if python_ok else "missing",
        f"Python {platform.python_version()}",
    )

    system_tk_ok, system_tk_detail = _system_tkinter_detail()
    local_tk_ok = False
    local_tk_detail = ""
    try:
        import tkinter

        local_tk_ok = True
        local_tk_detail = f"Tk {tkinter.TkVersion}"
    except Exception:
        pass
    if system_tk_ok:
        checks["tkinter"] = Check(
            "tkinter",
            "ok",
            system_tk_detail or local_tk_detail or "Tkinter hazır",
        )
    elif local_tk_ok:
        checks["tkinter"] = Check(
            "tkinter",
            "warn",
            f"{local_tk_detail} (yerel yedek); sistem Tk paketi eksik",
        )
    else:
        checks["tkinter"] = Check("tkinter", "missing", "Tkinter bulunamadı")
    tk_ok = system_tk_ok

    venv_check, packages_check = _venv_details(project_dir)
    checks["venv"] = venv_check
    checks["packages"] = packages_check

    system_tools_check, missing_tools = _system_tools_status()
    checks["system_tools"] = system_tools_check

    system_ffmpeg = shutil.which("ffmpeg") or ""
    system_ffprobe = shutil.which("ffprobe") or ""
    ffmpeg_path = find_ffmpeg()
    ffmpeg_version = _binary_version(ffmpeg_path, ("-version",))
    if system_ffmpeg:
        ffmpeg_detail = ffmpeg_version or system_ffmpeg
        ffmpeg_status = "ok" if ffmpeg_version else "warn"
    elif ffmpeg_version:
        ffmpeg_detail = f"{ffmpeg_version} (gömülü; sistem ffmpeg yok)"
        ffmpeg_status = "warn"
    else:
        ffmpeg_detail = "ffmpeg bulunamadı"
        ffmpeg_status = "warn"
    checks["ffmpeg"] = Check(
        "ffmpeg",
        ffmpeg_status,
        ffmpeg_detail,
        optional=True,
    )
    ffprobe_path = find_ffprobe()
    ffprobe_version = _binary_version(ffprobe_path, ("-version",))
    if system_ffprobe:
        ffprobe_detail = ffprobe_version or system_ffprobe
        ffprobe_status = "ok" if ffprobe_version else "warn"
    elif ffprobe_version:
        ffprobe_detail = ffprobe_version
        ffprobe_status = "ok"
    else:
        ffprobe_detail = "ffprobe bulunamadı (ffmpeg -i yedeği kullanılır)"
        ffprobe_status = "warn"
    checks["ffprobe"] = Check(
        "ffprobe",
        ffprobe_status,
        ffprobe_detail,
        optional=True,
    )

    js_name = ""
    js_version = ""
    for name in JS_RUNTIMES:
        version = _command_version(name)
        if version:
            js_name, js_version = name, version
            break
    checks["js_runtime"] = Check(
        "js_runtime",
        "ok" if js_name else "warn",
        js_version or "deno veya node bulunamadı",
        optional=True,
    )

    geckodriver_path = find_geckodriver()
    geckodriver_version = _binary_version(geckodriver_path)
    checks["geckodriver"] = Check(
        "geckodriver",
        "ok" if geckodriver_path else "warn",
        geckodriver_version or "Eksik (ilk kullanımda otomatik indirilir)",
        optional=True,
    )

    menu_path = menu_entry_path()
    menu_ok = entry_points_to_project(menu_path, project_dir)
    checks["menu_entry"] = Check(
        "menu_entry",
        "ok" if menu_ok else "off",
        str(menu_path) if menu_ok else "Kurulu değil",
        optional=True,
    )
    shortcut_path = desktop_shortcut_path()
    shortcut_ok = entry_points_to_project(shortcut_path, project_dir)
    checks["desktop_shortcut"] = Check(
        "desktop_shortcut",
        "ok" if shortcut_ok else "off",
        str(shortcut_path) if shortcut_ok else "Kurulu değil",
        optional=True,
    )

    missing_packages = _package_names(
        # ffmpeg paketi ffprobe'u da getirir; ikisinden biri sistemde yoksa
        # sistem paketini kurmayı öner. Gömülü ffmpeg yalnızca yedektir.
        missing_ffmpeg=not (system_ffmpeg and system_ffprobe),
        missing_tk=not tk_ok,
        missing_js=not js_name,
        missing_python=not python_ok,
        missing_venv=venv_check.status != "ok",
        missing_tools=missing_tools,
    )
    command = system_install_command(missing_packages)
    js_command = js_runtime_install_command(project_dir) if not js_name else []
    dependencies_ready = (
        python_ok
        and tk_ok
        and venv_check.status == "ok"
        and packages_check.status == "ok"
        and system_tools_check.status == "ok"
        and bool(system_ffmpeg and system_ffprobe)
        and bool(ffmpeg_version)
        and bool(js_name)
        and bool(geckodriver_path)
        and not missing_packages
    )

    return {
        "version": VERSION,
        "project_dir": str(project_dir),
        "package_manager": package_manager(),
        "missing_system_packages": missing_packages,
        "system_install_command": command,
        "js_install_command": js_command,
        "dependencies_ready": dependencies_ready,
        "app_running": is_app_running(),
        "checks": {key: check.as_dict() for key, check in checks.items()},
    }


def detect_json() -> str:
    return json.dumps(detect_all(), ensure_ascii=False, indent=2)
