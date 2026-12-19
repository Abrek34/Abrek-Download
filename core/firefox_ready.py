"""Firefox'u Abrek Download eklentisi hazır olarak başlatır.

Tarayıcı eklentisi normal Firefox sürümlerinde kalıcı olarak kurulamadığı
için (imza zorunluluğu) geckodriver üzerinden geçici eklenti yüklenir.
Böylece kullanıcı ``about:debugging`` adımlarıyla uğraşmadan, tek düğmeyle
video yakalamaya hazır bir Firefox penceresi açabilir.

Geckodriver sistemde yoksa kullanıcı düzeyinde indirilir; yönetici izni
gerekmez. İndirilen dosya ``~/.local/state/videoavci/bin/geckodriver``
altında saklanır.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from .config import LOG_DIR, PROJECT_DIR, STATE_DIR, normalize_api_token
from .i18n import current_language, t

log = logging.getLogger("videoavci.firefox_ready")

GECKODRIVER_VERSION = "v0.37.1"
GECKODRIVER_SHA256 = {
    "linux64": "e815130ea95983e162ae91843b48d3a3ce991735635fce83a647afde21e09f7e",
    "linux-aarch64": "8fd90b951422fbad5b56539fb344dff66eb3f986d615d8d6fde9f1f62dad610c",
}
GECKODRIVER_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
GECKODRIVER_MAX_MEMBERS = 64
GECKODRIVER_MAX_BINARY_BYTES = 32 * 1024 * 1024
XPI_MAX_BYTES = 64 * 1024 * 1024
XPI_MAX_MEMBERS = 4096
XPI_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
XPI_MAX_MANIFEST_BYTES = 1024 * 1024
GECKODRIVER_DIR = STATE_DIR / "bin"
GECKODRIVER_PATH = GECKODRIVER_DIR / "geckodriver"
READY_STATE = STATE_DIR / "firefox-ready.json"
READY_LOG = LOG_DIR / "firefox-ready.log"
XPI_PATH = PROJECT_DIR / "dist" / "Abrek-Download-firefox.xpi"
FIREFOX_ADBLOCK_DIR = STATE_DIR / "firefox-addons"
FIREFOX_ADBLOCK_MAX_AGE = 7 * 24 * 60 * 60
FIREFOX_ADBLOCK_MAX_BYTES = 64 * 1024 * 1024
ADBLOCK_EXTENSION_SPECS = (
    {
        "slug": "ublock-origin",
        "name": "uBlock Origin",
        "id": "uBlock0@raymondhill.net",
        "filename": "ublock-origin.xpi",
    },
    {
        "slug": "adguard-adblocker",
        "name": "AdGuard AdBlocker",
        "id": "adguardadblocker@adguard.com",
        "filename": "adguard-adblocker.xpi",
    },
)

ProgressCallback = Callable[[str], None]
_LAUNCH_LOCK = threading.Lock()
EXTENSION_HOST_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_PAIR_EXTENSION_SCRIPT = (
    "const done = arguments[arguments.length - 1];"
    "const token = arguments[0];"
    "if (typeof browser === 'undefined' || !browser.storage || !browser.storage.local) {"
    "  done({ok: false, error: 'storage yok'});"
    "  return;"
    "}"
    "browser.storage.local.get('settings').then((data) => {"
    "  const settings = Object.assign({autoSend: true, quality: 'best'}, (data && data.settings) || {});"
    "  settings.apiToken = String(token || '');"
    "  return browser.storage.local.set({settings});"
    "}).then(() => done({ok: true}), (error) => done({ok: false, error: String(error)}));"
)


def _notify(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        try:
            progress(message)
        except Exception:
            pass


def _state_dirs() -> None:
    for directory in (GECKODRIVER_DIR, LOG_DIR, XPI_PATH.parent, FIREFOX_ADBLOCK_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    for directory in (STATE_DIR, GECKODRIVER_DIR, LOG_DIR, FIREFOX_ADBLOCK_DIR):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass


def _open_private_append(path: Path):
    """Günlük/durum dosyasını yalnızca sahibinin erişebileceği izinle açar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(
        str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
    )
    try:
        os.fchmod(descriptor, 0o600)
    except OSError:
        pass
    return os.fdopen(descriptor, "ab", buffering=0)


def _firefox_version(path: str) -> str:
    """Firefox'un gerçekten çalıştığını doğrular; bozuk paketleri eler."""
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception:
        return ""
    output = (result.stdout or "").strip() or (result.stderr or "").strip()
    first = output.splitlines()[0].strip() if output else ""
    return first if "firefox" in first.lower() else ""


def find_firefox() -> str:
    """Sistemdeki çalışır Firefox çalıştırılabilir dosyasını bulur."""
    candidates = [
        os.environ.get("ABREK_FIREFOX", ""),
        shutil.which("firefox") or "",
        shutil.which("firefox-esr") or "",
        shutil.which("firefox-developer-edition") or "",
        shutil.which("firefox-nightly") or "",
        "/usr/bin/firefox",
        "/usr/lib/firefox/firefox",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if (
            path.is_file()
            and os.access(path, os.X_OK)
            and _firefox_version(str(path))
        ):
            return str(path)
    return ""


def find_geckodriver() -> str:
    """Sistemdeki veya daha önce indirilmiş çalışır geckodriver'ı bulur."""
    candidates = [
        os.environ.get("ABREK_GECKODRIVER", ""),
        shutil.which("geckodriver") or "",
        str(PROJECT_DIR / "bin" / "geckodriver"),
        str(GECKODRIVER_PATH),
        str(Path.home() / ".local" / "bin" / "geckodriver"),
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK) and _version_output(str(path)):
            return str(path)
    return ""


def _asset_name() -> str:
    machine = platform.machine().strip().lower()
    if machine in {"x86_64", "amd64"}:
        return "linux64"
    if machine in {"aarch64", "arm64"}:
        return "linux-aarch64"
    raise RuntimeError(t("firefox.geckodriver.unsupported_arch", arch=machine or "?"))


def geckodriver_download_url(timeout: float = 20.0) -> str:
    """Sabitlenmiş geckodriver sürümünün resmî indirme adresini döner.

    "latest" sürümünü GitHub API'sinden sorgulamak yerine bilinen sürüm
    kullanılır; indirilen ikilinin sürümü ayrıca doğrulanır. ``timeout``
    parametresi geriye uyumluluk için korunur.
    """
    del timeout
    asset = _asset_name()
    return (
        "https://github.com/mozilla/geckodriver/releases/download/"
        f"{GECKODRIVER_VERSION}/geckodriver-{GECKODRIVER_VERSION}-{asset}.tar.gz"
    )


def hmac_compare(actual: str, expected: str) -> bool:
    """Özetleri sabit zamanda karşılaştırır."""
    return hmac.compare_digest(str(actual), str(expected))


def geckodriver_archive_sha256() -> str:
    """Sabitlenmiş geckodriver arşivinin beklenen SHA-256 özetini döner."""
    asset = _asset_name()
    expected = GECKODRIVER_SHA256.get(asset, "")
    if not expected:
        raise RuntimeError(t("firefox.geckodriver.unsupported_arch", arch=asset))
    return expected


def _version_output(path: str) -> str:
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return ""
    return (result.stdout or result.stderr or "").splitlines()[0].strip()


def download_geckodriver(
    target: Path | None = None,
    progress: ProgressCallback | None = None,
) -> str:
    """Geckodriver'ı kullanıcı düzeyinde indirir ve çalıştırılabilir yapar."""
    _state_dirs()
    destination = Path(target) if target is not None else GECKODRIVER_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = geckodriver_download_url()
    _notify(progress, t("firefox.geckodriver.downloading"))
    request = urllib.request.Request(url, headers={"User-Agent": "Abrek-Download"})
    data = bytearray()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > GECKODRIVER_MAX_ARCHIVE_BYTES:
                    raise RuntimeError(t("firefox.geckodriver.too_large"))
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            t("firefox.geckodriver.download_failed", error=exc)
        ) from exc
    expected_sha256 = geckodriver_archive_sha256()
    actual_sha256 = hashlib.sha256(data).hexdigest()
    if not hmac_compare(actual_sha256, expected_sha256):
        raise RuntimeError(t("firefox.geckodriver.checksum_mismatch"))
    try:
        with tarfile.open(fileobj=io.BytesIO(bytes(data)), mode="r:gz") as archive:
            member = None
            count = 0
            for item in archive:
                count += 1
                if count > GECKODRIVER_MAX_MEMBERS:
                    raise RuntimeError(t("firefox.geckodriver.too_many_members"))
                if item.isfile() and Path(item.name).name == "geckodriver":
                    if item.size > GECKODRIVER_MAX_BINARY_BYTES:
                        raise RuntimeError(t("firefox.geckodriver.binary_too_large"))
                    if member is None:
                        member = item
            if member is None:
                raise RuntimeError(t("firefox.geckodriver.missing_binary"))
            extracted = archive.extractfile(member)
            if extracted is None:
                raise RuntimeError(t("firefox.geckodriver.unreadable_archive"))
            binary = extracted.read(GECKODRIVER_MAX_BINARY_BYTES + 1)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            t("firefox.geckodriver.archive_open_failed", error=exc)
        ) from exc
    if len(binary) > GECKODRIVER_MAX_BINARY_BYTES:
        raise RuntimeError(t("firefox.geckodriver.binary_too_large"))

    handle = tempfile.NamedTemporaryFile(
        prefix=".geckodriver-",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(binary)
        temporary.chmod(0o755)
        version = _version_output(str(temporary))
        expected = GECKODRIVER_VERSION.lstrip("v")
        if not version:
            raise RuntimeError(t("firefox.geckodriver.not_runnable"))
        if expected and expected not in version:
            raise RuntimeError(
                t(
                    "firefox.geckodriver.version_mismatch",
                    expected=GECKODRIVER_VERSION,
                    found=version,
                )
            )
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    _notify(progress, t("firefox.geckodriver.ready_version", version=version))
    return str(destination)


def ensure_geckodriver(progress: ProgressCallback | None = None) -> str:
    """Geckodriver varsa yolunu döner, yoksa indirir."""
    found = find_geckodriver()
    if found:
        _notify(progress, t("firefox.geckodriver.ready"))
        return found
    return download_geckodriver(progress=progress)


def _xpi_addon_info(path: Path) -> tuple[str, bool]:
    """XPI içindeki eklenti kimliğini ve imza bütünlüğünü doğrular.

    Yalnızca ``META-INF`` altında bir ``.rsa`` dosyası görmek yeterli değildir;
    Mozilla imzalı paketlerde ``META-INF/manifest.mf`` ve eşleşen bir ``.sf``
    dosyası da bulunur. Aşırı büyük paketler, çok sayıda öğe, yinelenen veya
    yol geçişi içeren adlar reddedilir.
    """
    try:
        info = path.stat()
        if not path.is_file() or info.st_size <= 0 or info.st_size > XPI_MAX_BYTES:
            return "", False
    except OSError:
        return "", False
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > XPI_MAX_MEMBERS:
                return "", False
            names: set[str] = set()
            total = 0
            for item in infos:
                name = item.filename
                if (
                    not name
                    or name.startswith(("/", "\\"))
                    or "\\" in name
                    or any(
                        part in {"", ".", ".."}
                        for part in name.split("/")[:-1]
                    )
                ):
                    return "", False
                if name in names:
                    return "", False
                names.add(name)
                total += max(0, item.file_size)
                if total > XPI_MAX_UNCOMPRESSED_BYTES:
                    return "", False
            if "manifest.json" not in names:
                return "", False
            if archive.testzip() is not None:
                return "", False
            with archive.open("manifest.json") as handle:
                raw_manifest = handle.read(XPI_MAX_MANIFEST_BYTES + 1)
            if len(raw_manifest) > XPI_MAX_MANIFEST_BYTES:
                return "", False
            manifest = json.loads(raw_manifest.decode("utf-8"))
    except Exception:
        return "", False
    if not isinstance(manifest, dict):
        return "", False
    settings = (
        manifest.get("browser_specific_settings")
        or manifest.get("applications")
        or {}
    )
    gecko = settings.get("gecko") if isinstance(settings, dict) else {}
    addon_id = (
        str(gecko.get("id") or "").strip() if isinstance(gecko, dict) else ""
    )
    signed = "META-INF/manifest.mf" in names and any(
        name.startswith("META-INF/")
        and name.endswith(".rsa")
        and name[:-4] + ".sf" in names
        for name in names
    )
    return addon_id, signed


def _valid_adblock_xpi(path: Path, spec: dict[str, str]) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
    except OSError:
        return False
    addon_id, signed = _xpi_addon_info(path)
    return addon_id == spec["id"] and signed


def adblock_download_url(spec: dict[str, str]) -> str:
    return (
        "https://addons.mozilla.org/firefox/downloads/latest/"
        f"{spec['slug']}/latest.xpi"
    )


def download_adblock_extension(
    spec: dict[str, str],
    target: Path | None = None,
    progress: ProgressCallback | None = None,
    timeout: float = 90.0,
) -> str:
    """Resmî AMO imzalı reklam engelleyici XPI'sini indirip önbelleğe alır."""
    destination = (
        Path(target)
        if target is not None
        else FIREFOX_ADBLOCK_DIR / spec["filename"]
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = adblock_download_url(spec)
    _notify(progress, t("firefox.adblock.downloading", name=spec["name"]))
    request = urllib.request.Request(url, headers={"User-Agent": "Abrek-Download"})
    handle = tempfile.NamedTemporaryFile(
        prefix=".adblock-",
        suffix=".xpi",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    total = 0
    try:
        with handle:
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > FIREFOX_ADBLOCK_MAX_BYTES:
                            raise RuntimeError(
                                t(
                                    "firefox.adblock.too_large",
                                    name=spec["name"],
                                )
                            )
                        handle.write(chunk)
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(
                    t(
                        "firefox.adblock.download_failed",
                        name=spec["name"],
                        error=exc,
                    )
                ) from exc
        if total <= 0:
            raise RuntimeError(
                t("firefox.adblock.empty", name=spec["name"])
            )
        addon_id, signed = _xpi_addon_info(temporary)
        if addon_id != spec["id"] or not signed:
            raise RuntimeError(
                t("firefox.adblock.invalid", name=spec["name"])
            )
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return str(destination)


def ensure_adblock_xpis(
    progress: ProgressCallback | None = None,
) -> list[tuple[dict[str, str], Path]]:
    """AdGuard ve uBlock Origin XPI'lerini hazırlar; bayatsa günceller.

    İndirme başarısız olursa geçerli önbellek kullanılır; o da yoksa ilgili
    engelleyici atlanır ve Firefox'un açılması engellenmez.
    """
    FIREFOX_ADBLOCK_DIR.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[dict[str, str], Path]] = []
    current = time.time()
    for spec in ADBLOCK_EXTENSION_SPECS:
        target = FIREFOX_ADBLOCK_DIR / spec["filename"]
        valid = _valid_adblock_xpi(target, spec)
        try:
            stale = (
                not valid
                or current - target.stat().st_mtime > FIREFOX_ADBLOCK_MAX_AGE
            )
        except OSError:
            stale = True
        if stale:
            try:
                download_adblock_extension(spec, target, progress=progress)
                valid = True
            except Exception as exc:
                log.warning("%s reklam engelleyicisi hazırlanamadı: %s", spec["name"], exc)
                if valid:
                    _notify(
                        progress,
                        t("firefox.adblock.update_failed", name=spec["name"]),
                    )
                else:
                    _notify(
                        progress,
                        t("firefox.adblock.download_skipped", name=spec["name"]),
                    )
                    continue
        if valid:
            prepared.append((spec, target))
    return prepared


def _install_addon(
    port: int,
    session_id: str,
    path: str | Path,
    *,
    timeout: float = 60.0,
) -> str:
    installed = _http_json(
        "POST",
        port,
        f"/session/{session_id}/moz/addon/install",
        {"path": str(path), "temporary": True},
        timeout=timeout,
    )
    return str(installed.get("value") or "")


def _recorded_blocker_ids(state: dict) -> list[str]:
    raw = state.get("blockers")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item]


def _missing_blocker_specs(installed: list[str]) -> list[dict[str, str]]:
    have = set(installed)
    return [spec for spec in ADBLOCK_EXTENSION_SPECS if spec["id"] not in have]


def _install_missing_blockers(
    port: int,
    session_id: str,
    installed: list[str],
    progress: ProgressCallback | None = None,
) -> list[str]:
    """Eksik reklam engelleyicilerini açık Firefox oturumuna kurar.

    Kurulumu başarısız olan engelleyici diğerlerini ve tarayıcıyı engellemez;
    kurulan eklenti kimlikleri listesi döner.
    """
    blocker_ids = list(installed)
    missing = _missing_blocker_specs(blocker_ids)
    if not missing:
        return blocker_ids
    missing_ids = {spec["id"] for spec in missing}
    _notify(progress, t("firefox.adblock.preparing"))
    for spec, blocker_xpi in ensure_adblock_xpis(progress=progress):
        if spec["id"] not in missing_ids:
            continue
        try:
            blocker_id = _install_addon(
                port, session_id, blocker_xpi, timeout=120
            )
            if not blocker_id:
                raise RuntimeError(t("firefox.adblock.missing_id"))
            if blocker_id not in blocker_ids:
                blocker_ids.append(blocker_id)
            _notify(progress, t("firefox.adblock.loaded", name=spec["name"]))
        except Exception as exc:
            # Reklam engelleyici yüklenemezse Abrek eklentisi yine çalışsın.
            log.warning("%s Firefox'a yüklenemedi: %s", spec["name"], exc)
            _notify(
                progress,
                t("firefox.adblock.load_failed", name=spec["name"]),
            )
    return blocker_ids


def build_xpi(project_dir: Path = PROJECT_DIR) -> Path:
    """Firefox eklentisini dağıtılabilir bir XPI olarak paketler."""
    source = Path(project_dir) / "extension" / "firefox"
    if not (source / "manifest.json").is_file():
        raise RuntimeError(t("firefox.extension.not_found", source=source))
    destination = Path(project_dir) / "dist" / "Abrek-Download-firefox.xpi"
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_root = source.resolve()
    files = []
    for path in sorted(source.rglob("*")):
        if (
            "__pycache__" in path.parts
            or path.name.startswith(".")
            or path.is_symlink()
            or not path.is_file()
        ):
            continue
        try:
            path.resolve().relative_to(source_root)
        except ValueError:
            continue
        files.append(path)
    handle = tempfile.NamedTemporaryFile(
        prefix=".abrek-xpi-",
        suffix=".xpi",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, path.relative_to(source).as_posix())
            if "manifest.json" not in archive.namelist():
                raise RuntimeError(t("firefox.build.missing_manifest"))
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return destination


def _http_json(
    method: str,
    port: int,
    path: str,
    payload: dict | None = None,
    timeout: float = 30.0,
) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body).get("value", {}).get("message") or body
        except Exception:
            detail = body
        raise RuntimeError(str(detail)[:400] or f"HTTP {exc.code}") from exc
    try:
        return json.loads(body) if body else {}
    except ValueError as exc:
        raise RuntimeError(
            t("firefox.http.invalid_json", body=body[:200])
        ) from exc


def _extension_popup_url(
    port: int,
    session_id: str,
    addon: str,
    *,
    timeout: float = 30.0,
) -> str:
    """Geçici eklentinin moz-extension sayfa adresini döndürür."""
    try:
        _http_json(
            "POST",
            port,
            f"/session/{session_id}/moz/context",
            {"context": "chrome"},
            timeout=timeout,
        )
        result = _http_json(
            "POST",
            port,
            f"/session/{session_id}/execute/sync",
            {
                "script": (
                    "const id = arguments[0];"
                    "const policy = typeof WebExtensionPolicy !== 'undefined'"
                    "  ? WebExtensionPolicy.getByID(id) : null;"
                    "return policy && policy.mozExtensionHostname"
                    "  ? String(policy.mozExtensionHostname) : '';"
                ),
                "args": [addon],
            },
            timeout=timeout,
        )
    finally:
        try:
            _http_json(
                "POST",
                port,
                f"/session/{session_id}/moz/context",
                {"context": "content"},
                timeout=timeout,
            )
        except Exception:
            pass
    host = str(result.get("value") or "").strip()
    if not EXTENSION_HOST_RE.fullmatch(host):
        return ""
    return f"moz-extension://{host}/popup.html"


def _pair_extension_token(
    port: int,
    session_id: str,
    addon: str,
    token: str,
    *,
    timeout: float = 30.0,
) -> bool:
    """Geçici Firefox eklentisinin erişim anahtarını uygulama anahtarıyla eşler.

    Eşleştirme, kullanıcının açık sekmesini geçici olarak eklenti sayfasına
    yönlendirmemek için ayrı bir sekmede yapılır; sekme işlem sonunda
    kapatılır ve önceki pencereye geri dönülür.
    """
    popup_url = _extension_popup_url(port, session_id, addon, timeout=timeout)
    if not popup_url:
        return False
    original_handle = ""
    new_handle = ""
    switched = False
    try:
        window = _http_json(
            "GET", port, f"/session/{session_id}/window", timeout=timeout
        )
        original_handle = str(window.get("value") or "")
        created = _http_json(
            "POST",
            port,
            f"/session/{session_id}/window/new",
            {"type": "tab"},
            timeout=timeout,
        )
        created_value = created.get("value")
        if isinstance(created_value, dict):
            new_handle = str(created_value.get("handle") or "")
        elif isinstance(created_value, str):
            new_handle = created_value
        if not new_handle:
            raise RuntimeError("Eklenti eşleştirme sekmesi açılamadı")
        _http_json(
            "POST",
            port,
            f"/session/{session_id}/window",
            {"handle": new_handle},
            timeout=timeout,
        )
        switched = True
        _http_json(
            "POST",
            port,
            f"/session/{session_id}/url",
            {"url": popup_url},
            timeout=timeout,
        )
        result = _http_json(
            "POST",
            port,
            f"/session/{session_id}/execute/async",
            {"script": _PAIR_EXTENSION_SCRIPT, "args": [token]},
            timeout=timeout,
        )
        payload = result.get("value")
        return bool(isinstance(payload, dict) and payload.get("ok"))
    finally:
        if switched and new_handle:
            try:
                _http_json(
                    "DELETE",
                    port,
                    f"/session/{session_id}/window",
                    timeout=min(timeout, 10.0),
                )
            except Exception:
                pass
        if switched and original_handle and original_handle != new_handle:
            try:
                _http_json(
                    "POST",
                    port,
                    f"/session/{session_id}/window",
                    {"handle": original_handle},
                    timeout=timeout,
                )
            except Exception:
                pass


def _pair_extension_token_safe(
    port: int,
    session_id: str,
    addon: str,
    api_token: str,
) -> bool:
    """Geçerli token varsa eklentiyi eşleştirir; hata tarayıcıyı engellemez."""
    token = normalize_api_token(api_token)
    if not token:
        log.warning("Eklenti erişim anahtarı boş; otomatik eşleştirme atlandı")
        return False
    if not addon or not port or not session_id:
        log.warning("Eklenti erişim anahtarı otomatik eşleştirilemedi: oturum bilgisi eksik")
        return False
    try:
        paired = _pair_extension_token(port, session_id, addon, token)
    except Exception as exc:
        log.warning("Eklenti erişim anahtarı otomatik eşleştirilemedi: %s", exc)
        return False
    if not paired:
        log.warning("Eklenti erişim anahtarı otomatik eşleştirilemedi")
    return paired


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        state = stat.rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return True
    return state != "Z"


def _load_state() -> dict:
    try:
        data = json.loads(READY_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: dict) -> None:
    _state_dirs()
    temporary = READY_STATE.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, READY_STATE)


def _clear_state() -> None:
    try:
        READY_STATE.unlink()
    except OSError:
        pass


def _stop_process(pid: int) -> None:
    if not _pid_alive(pid):
        return

    def signal_group(sig: int) -> None:
        # Geckodriver start_new_session ile başlatılır; kendi süreç grubunun
        # lideridir. Grubu sonlandırmak, çocuğu olan Firefox'un da kapanmasını
        # sağlar.
        try:
            os.killpg(pid, sig)
        except OSError:
            try:
                os.kill(pid, sig)
            except OSError:
                pass

    signal_group(15)
    for _ in range(20):
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    signal_group(9)


def _focus_existing(state: dict) -> str:
    pid = int(state.get("pid") or 0)
    port = int(state.get("port") or 0)
    session = str(state.get("session_id") or "")
    addon = str(state.get("addon") or "")
    if not (pid and port and session and _pid_alive(pid)):
        return ""
    try:
        # Geckodriver, açık bir oturum varken /status üzerinde ready=false
        # döndürür. Bu yüzden hazır olma bayrağına değil, oturumun kendisine
        # erişilebilmesine bakılır.
        _http_json("GET", port, "/status", timeout=2)
        handle = _http_json(
            "GET", port, f"/session/{session}/window", timeout=3
        ).get("value")
        if handle:
            _http_json(
                "POST",
                port,
                f"/session/{session}/window",
                {"handle": handle},
                timeout=3,
            )
        try:
            _http_json(
                "POST",
                port,
                f"/session/{session}/execute/sync",
                {"script": "window.focus()", "args": []},
                timeout=3,
            )
        except Exception:
            pass
        return addon or t("firefox.ready_word")
    except Exception:
        return ""


def _is_geckodriver_pid(pid: int) -> bool:
    """Bekleyen PID'nin gerçekten geckodriver olduğunu doğrular.

    Eski durum dosyasındaki PID başka bir sürece ait olabilir; yanlışlıkla
    kullanıcı sürecini sonlandırmamak için komut satırı denetlenir.
    """
    if not _pid_alive(pid):
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return "geckodriver" in raw.replace(b"\0", b" ").decode("utf-8", "replace")


def _cleanup_stale_state() -> None:
    state = _load_state()
    if not state:
        return
    pid = int(state.get("pid") or 0)
    if pid and _is_geckodriver_pid(pid):
        _stop_process(pid)
    _clear_state()


def _watch_browser_process(process: subprocess.Popen, session_id: str) -> None:
    """Geckodriver/Firefox kapanınca süreci toplar ve durum dosyasını temizler."""
    try:
        process.wait()
    except Exception:
        return
    try:
        state = _load_state()
        if str(state.get("session_id") or "") == session_id:
            _clear_state()
    except Exception:
        pass


def _log_tail(limit: int = 600) -> str:
    try:
        text = READY_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:].strip()


def _rotate_log() -> None:
    try:
        if READY_LOG.exists() and READY_LOG.stat().st_size > 2 * 1024 * 1024:
            READY_LOG.unlink()
    except OSError:
        pass


def launch_firefox_ready(
    progress: ProgressCallback | None = None,
    home_url: str = "about:newtab",
    project_dir: Path = PROJECT_DIR,
    api_token: str = "",
) -> str:
    """Firefox'u eklenti yüklenmiş olarak açar.

    Başarılıysa eklenti kimliğini, zaten açıksa ``hazır`` metnini döner.
    Hata durumunda ``RuntimeError`` yükseltir.
    """
    if not _LAUNCH_LOCK.acquire(blocking=False):
        raise RuntimeError(t("firefox.launch.busy"))

    process: subprocess.Popen | None = None
    port = 0
    session_id = ""
    try:
        state = _load_state()
        existing = _focus_existing(state)
        if existing:
            recorded = _recorded_blocker_ids(state)
            existing_port = int(state.get("port") or 0)
            existing_session = str(state.get("session_id") or "")
            existing_addon = str(state.get("addon") or "")
            # Önceki sürümden açık kalan veya token'ı değişmiş oturumu da
            # eşleştir; aksi halde eklenti 403 alıp sessizce başarısız olur.
            if existing_addon:
                _pair_extension_token_safe(
                    existing_port, existing_session, existing_addon, api_token
                )
            if not _missing_blocker_specs(recorded):
                _notify(progress, t("firefox.launch.already_open"))
                return existing
            # Önceki sürümden kalan veya eksiği bulunan açık oturuma eksik
            # reklam engelleyicilerini kurmayı dene; tarayıcıyı kapatma.
            if existing_port and existing_session:
                blocker_ids = _install_missing_blockers(
                    existing_port,
                    existing_session,
                    recorded,
                    progress=progress,
                )
                if blocker_ids != recorded:
                    state["blockers"] = blocker_ids
                    _save_state(state)
            _notify(progress, t("firefox.launch.already_open"))
            return existing
        if state:
            _cleanup_stale_state()

        firefox = find_firefox()
        if not firefox:
            raise RuntimeError(t("firefox.launch.firefox_missing"))
        geckodriver = ensure_geckodriver(progress)
        xpi = build_xpi(project_dir)

        _state_dirs()
        _rotate_log()
        port = _free_port()
        _notify(progress, t("firefox.launch.preparing"))
        with _open_private_append(READY_LOG) as log_handle:
            log_handle.write(
                (
                    "\n--- "
                    + t(
                        "firefox.log.banner",
                        time=time.strftime("%Y-%m-%d %H:%M:%S"),
                    )
                    + " ---\n"
                ).encode()
            )
            process = subprocess.Popen(
                [geckodriver, "--port", str(port), "--allow-system-access"],
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                start_new_session=True,
                close_fds=True,
            )

        deadline = time.time() + 20
        ready = False
        while time.time() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    t(
                        "firefox.launch.geckodriver_failed",
                        detail=_log_tail(300)
                        or t("firefox.launch.log_hint"),
                    )
                )
            try:
                status = _http_json("GET", port, "/status", timeout=2)
                if status.get("value", {}).get("ready"):
                    ready = True
                    break
            except Exception:
                time.sleep(0.2)
        if not ready:
            raise RuntimeError(t("firefox.launch.geckodriver_timeout"))

        payload = {
            "capabilities": {
                "alwaysMatch": {
                    "browserName": "firefox",
                    "acceptInsecureCerts": True,
                    "moz:firefoxOptions": {
                        "binary": firefox,
                        "args": ["-new-instance"],
                        "prefs": {
                            "intl.locale.requested": current_language(),
                            "browser.shell.checkDefaultBrowser": False,
                            "browser.aboutwelcome.enabled": False,
                            "browser.startup.homepage_override.mstone": "ignore",
                        },
                    },
                }
            }
        }
        session = _http_json("POST", port, "/session", payload, timeout=90)
        session_id = str(session.get("value", {}).get("sessionId") or "")
        if not session_id:
            raise RuntimeError(t("firefox.launch.session_failed"))

        addon = _install_addon(port, session_id, xpi, timeout=60)
        if not addon:
            raise RuntimeError(t("firefox.launch.addon_failed"))

        blocker_ids = _install_missing_blockers(
            port, session_id, [], progress=progress
        )

        _pair_extension_token_safe(port, session_id, addon, api_token)

        try:
            _http_json(
                "POST",
                port,
                f"/session/{session_id}/url",
                {"url": home_url},
                timeout=60,
            )
        except Exception:
            # Ana sayfa açılamasa bile eklenti hazırdır; pencere kullanılabilir.
            pass

        _save_state(
            {
                "pid": process.pid,
                "port": port,
                "session_id": session_id,
                "addon": addon,
                "blockers": blocker_ids,
                "started_at": time.time(),
            }
        )
        threading.Thread(
            target=_watch_browser_process,
            args=(process, session_id),
            name="abrek-firefox-watch",
            daemon=True,
        ).start()
        _notify(progress, t("firefox.launch.launched"))
        return addon
    except Exception:
        if port and session_id:
            try:
                _http_json("DELETE", port, f"/session/{session_id}", timeout=5)
            except Exception:
                pass
        if process is not None:
            _stop_process(process.pid)
        _clear_state()
        raise
    finally:
        _LAUNCH_LOCK.release()


def main() -> int:
    """Komut satırından hazır Firefox başlatma veya geckodriver kurulumu."""
    import argparse

    parser = argparse.ArgumentParser(description=t("firefox.cli.description"))
    parser.add_argument("--url", default="about:newtab", help=t("firefox.cli.url_help"))
    parser.add_argument(
        "--install-geckodriver",
        action="store_true",
        help=t("firefox.cli.install_help"),
    )
    args = parser.parse_args()

    def report(message: str) -> None:
        print(message, flush=True)

    if args.install_geckodriver:
        try:
            path = ensure_geckodriver(report)
        except Exception as exc:
            print(t("firefox.cli.error", error=exc), flush=True)
            return 1
        print(t("firefox.cli.geckodriver_ready", path=path), flush=True)
        return 0

    api_token = ""
    try:
        from .config import Config

        api_token = str(Config().get("api_token", "") or "")
    except Exception:
        api_token = ""
    try:
        addon = launch_firefox_ready(
            report, home_url=args.url, api_token=api_token
        )
    except Exception as exc:
        print(t("firefox.cli.error", error=exc), flush=True)
        return 1
    print(t("firefox.cli.addon_ready", addon=addon), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
