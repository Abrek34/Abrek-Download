#!/usr/bin/env bash
# Abrek Download'yu ve gerekli tüm bağımlılıkları kurar.
#
# Kullanım:
#   ./install.sh                  # tüm bağımlılıkları kur + uygulama menüsü kısayolu
#   ./install.sh --prepare        # tüm bağımlılıkları kur (ffmpeg, Tkinter, Python paketleri, curl, CA sertifikaları, xdg-utils, xdg-user-dirs, libnotify, PyGObject, deno, geckodriver)
#   ./install.sh --bootstrap      # yalnızca kurulum arayüzü ön hazırlığı (sistem araçları + Python ortamı)
#   ./install.sh --menu           # yalnızca uygulama menüsü kısayolu
#   ./install.sh --desktop        # yalnızca masaüstü kısayolu
#   ./install.sh --all            # uygulama menüsü + masaüstü kısayolu
#   ./install.sh --all --prepare  # tüm bağımlılıklar + iki kısayol
#   ./install.sh --uninstall      # kısayolları kaldır (ayarlar/indirmeler korunur)
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS_DIR="$DATA_HOME/applications"
ICON_DIR="$DATA_HOME/icons/hicolor/256x256/apps"
PYTHON="${PYTHON:-python3}"
PACMAN_LOCK="${ABREK_PACMAN_LOCK:-/var/lib/pacman/db.lck}"

# Kullanıcı düzeyinde kurulan deno gibi araçları bulabilmek için.
export PATH="$HOME/.local/bin:$PATH"

# shellcheck source=deps.sh
if [ ! -f "$PROJECT_DIR/deps.sh" ]; then
    echo "Hata: deps.sh bulunamadı: $PROJECT_DIR/deps.sh" >&2
    exit 1
fi
source "$PROJECT_DIR/deps.sh"

# Tk sisteme kurulu değilse isteğe bağlı yerel Tk paketini kullan.
prepare_local_tk() {
    if "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
        return 0
    fi
    local root
    for root in "${ABREK_TK_ROOT:-}" "$HOME/.local/opt/tk" "$PROJECT_DIR/.tk"; do
        [ -n "$root" ] || continue
        if [ -f "$root/usr/lib/libtk8.6.so" ]; then
            export LD_LIBRARY_PATH="$root/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
            if [ -d "$root/usr/lib/tk8.6" ]; then
                export TK_LIBRARY="$root/usr/lib/tk8.6"
            fi
            return 0
        fi
    done
}
prepare_local_tk

install_menu=0
install_desktop=0
prepare=0
bootstrap=0
uninstall=0

usage() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 && !/^#/ { exit }' "${BASH_SOURCE[0]}"
}

if [ "$#" -eq 0 ]; then
    install_menu=1
    prepare=1
fi

while [ "$#" -gt 0 ]; do
    case "$1" in
        --menu) install_menu=1 ;;
        --desktop) install_desktop=1 ;;
        --all) install_menu=1; install_desktop=1 ;;
        --prepare|--deps) prepare=1 ;;
        --bootstrap) bootstrap=1 ;;
        --uninstall) uninstall=1 ;;
        -h|--help) usage; exit 0 ;;
        *)
            echo "Bilinmeyen seçenek: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

desktop_directory() {
    if [ -n "${XDG_DESKTOP_DIR:-}" ]; then
        printf '%s\n' "$XDG_DESKTOP_DIR"
        return
    fi
    if command -v xdg-user-dir >/dev/null 2>&1; then
        local value
        value="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
        if [ -n "$value" ]; then
            printf '%s\n' "$value"
            return
        fi
    fi
    printf '%s\n' "$HOME/Desktop"
}

write_entry() {
    local target="$1"
    local source="$PROJECT_DIR/VideoAvci.desktop"
    mkdir -p "$(dirname -- "$target")"
    ABREK_PROJECT_DIR="$PROJECT_DIR" awk '
        /^Exec=/ { print "Exec=\"" ENVIRON["ABREK_PROJECT_DIR"] "/baslat.sh\""; next }
        /^Icon=/ { print "Icon=" ENVIRON["ABREK_PROJECT_DIR"] "/assets/icon.png"; next }
        { print }
    ' "$source" > "$target"
    chmod +x "$target"
    if command -v gio >/dev/null 2>&1; then
        gio set "$target" metadata::trusted true >/dev/null 2>&1 || true
    fi
}

refresh_caches() {
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
    fi
}

# ------------------------------------------------------------------ bağımlılıklar
detect_package_manager() {
    local manager
    for manager in pacman apt-get dnf zypper; do
        if command -v "$manager" >/dev/null 2>&1; then
            printf '%s\n' "$manager"
            return 0
        fi
    done
    return 0
}

system_package_for() {
    local manager="$1" dep="$2"
    case "$dep" in
        python)
            if [ "$manager" = "pacman" ]; then
                printf '%s\n' "python"
            else
                printf '%s\n' "python3"
            fi
            ;;
        ffmpeg)
            printf '%s\n' "ffmpeg"
            ;;
        tk)
            case "$manager" in
                pacman) printf '%s\n' "tk" ;;
                apt-get) printf '%s\n' "python3-tk" ;;
                dnf) printf '%s\n' "python3-tkinter" ;;
                zypper) printf '%s\n' "python3-tk" ;;
            esac
            ;;
        venv)
            case "$manager" in
                pacman) printf '%s\n' "python" ;;
                apt-get) printf '%s\n' "python3-venv" ;;
                dnf|zypper) printf '%s\n' "python3-pip" ;;
            esac
            ;;
        curl)
            printf '%s\n' "curl"
            ;;
        ca_certificates)
            printf '%s\n' "ca-certificates"
            ;;
        xdg_utils)
            printf '%s\n' "xdg-utils"
            ;;
        xdg_user_dirs)
            printf '%s\n' "xdg-user-dirs"
            ;;
        notify)
            case "$manager" in
                pacman|dnf) printf '%s\n' "libnotify" ;;
                apt-get) printf '%s\n' "libnotify-bin" ;;
                zypper) printf '%s\n' "libnotify-tools" ;;
            esac
            ;;
        gio)
            case "$manager" in
                pacman) printf '%s\n' "python-gobject" ;;
                apt-get) printf '%s\n' "python3-gi" ;;
                dnf|zypper) printf '%s\n' "python3-gobject" ;;
            esac
            ;;
    esac
}

# Sistem CA sertifika demeti var mı? (curl/Python HTTPS doğrulaması için.)
ca_certificates_available() {
    local file
    if [ -n "${SSL_CERT_FILE:-}" ] && [ -f "${SSL_CERT_FILE}" ]; then
        return 0
    fi
    for file in \
        /etc/ssl/cert.pem \
        /etc/ssl/certs/ca-certificates.crt \
        /etc/pki/tls/certs/ca-bundle.crt \
        /etc/ssl/ca-bundle.pem \
        /var/lib/ca-certificates/ca-bundle.pem; do
        if [ -f "$file" ]; then
            return 0
        fi
    done
    return 1
}

# Yerel SNI tepsi köprüsü için PyGObject (Gio/GLib) kullanılabilir mi?
system_gio_available() {
    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        return 1
    fi
    "$PYTHON" -c "import gi; gi.require_version('Gio', '2.0'); from gi.repository import Gio" >/dev/null 2>&1
}

# Yerel Tk yedeği (LD_LIBRARY_PATH) devre dışıyken sistem Tkinter'ı denetler.
# Böylece ~/.local/opt/tk yedeği varken eksik sistem tk paketi atlanmaz.
system_tkinter_available() {
    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        return 1
    fi
    if command -v env >/dev/null 2>&1; then
        env -u LD_LIBRARY_PATH -u TK_LIBRARY "$PYTHON" -c "import tkinter" >/dev/null 2>&1
    else
        LD_LIBRARY_PATH="" TK_LIBRARY="" "$PYTHON" -c "import tkinter" >/dev/null 2>&1
    fi
}

# Terminalde sudo (gerekiyorsa parola sorar), masaüstü/GUI kurulumunda önce
# önbellekteki sudo, yoksa pkexec (polkit pencere açar) kullanılır.
# Root ise doğrudan çalıştırır.
run_as_root() {
    if [ "$#" -eq 0 ]; then
        return 127
    fi
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
        return $?
    fi
    local -a command=("$@")
    local program="${command[0]}" resolved=""
    if [[ "$program" != */* ]]; then
        resolved="$(command -v "$program" 2>/dev/null || true)"
        if [ -n "$resolved" ]; then
            command[0]="$resolved"
        fi
    fi
    if command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
        echo "Yönetici izni kullanılıyor (sudo)…"
        sudo -n "${command[@]}"
        return $?
    fi
    if [ -t 0 ] && command -v sudo >/dev/null 2>&1; then
        echo "Yönetici izni isteniyor (sudo)…"
        sudo "${command[@]}"
        return $?
    fi
    if command -v pkexec >/dev/null 2>&1 && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        echo "Yönetici izni isteniyor (pkexec)…"
        pkexec "${command[@]}"
        return $?
    fi
    if command -v sudo >/dev/null 2>&1; then
        echo "Yönetici izni isteniyor (sudo)…"
        sudo "${command[@]}"
        return $?
    fi
    if command -v pkexec >/dev/null 2>&1; then
        echo "Yönetici izni isteniyor (pkexec)…"
        pkexec "${command[@]}"
        return $?
    fi
    echo "Hata: Yönetici izni için sudo veya pkexec bulunamadı." >&2
    return 127
}

manual_package_command() {
    local manager="$1"
    shift
    case "$manager" in
        pacman) printf 'sudo pacman -S --needed %s\n' "$*" ;;
        apt-get) printf 'sudo apt-get install -y %s\n' "$*" ;;
        dnf) printf 'sudo dnf install -y %s\n' "$*" ;;
        zypper) printf 'sudo zypper install %s\n' "$*" ;;
        *) printf '%s\n' "$*" ;;
    esac
}

# Pacman kilit dosyası var ama onu tutan bir paket yöneticisi çalışmıyorsa
# (ör. yarım kalmış önceki işlemden) kilit bayatlamıştır.
pacman_lock_is_stale() {
    [ -e "$PACMAN_LOCK" ] || return 1
    if command -v pgrep >/dev/null 2>&1; then
        local name
        for name in pacman pamac packagekitd discover octopi pikaur yay paru; do
            if pgrep -x "$name" >/dev/null 2>&1; then
                return 1
            fi
        done
        return 0
    fi
    local comm_file comm
    for comm_file in /proc/[0-9]*/comm; do
        [ -r "$comm_file" ] || continue
        read -r comm < "$comm_file" || continue
        case "$comm" in
            pacman|pamac|packagekitd|discover|octopi|pikaur|yay|paru) return 1 ;;
        esac
    done
    return 0
}

install_system_packages() {
    local manager="$1"
    shift
    local packages=("$@")
    [ "${#packages[@]}" -gt 0 ] || return 0
    case "$manager" in
        pacman)
            if pacman_lock_is_stale; then
                echo "Eski pacman kilit dosyası temizleniyor: $PACMAN_LOCK"
                local pacman_bin
                pacman_bin="$(command -v pacman || printf '%s' pacman)"
                # Kilit temizleme ve kurulum tek yetki isteminde yapılır.
                run_as_root bash -c \
                    'lock="$1"; shift; rm -f -- "$lock" && exec "$1" -S --needed --noconfirm "${@:2}"' \
                    _ "$PACMAN_LOCK" "$pacman_bin" "${packages[@]}"
            else
                run_as_root pacman -S --needed --noconfirm "${packages[@]}"
            fi
            ;;
        apt-get)
            if ! run_as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${packages[@]}"; then
                echo "Paket listesi güncelleniyor…"
                run_as_root env DEBIAN_FRONTEND=noninteractive apt-get update || true
                run_as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${packages[@]}"
            fi
            ;;
        dnf)
            run_as_root dnf install -y "${packages[@]}"
            ;;
        zypper)
            run_as_root zypper --non-interactive install "${packages[@]}"
            ;;
        *)
            return 127
            ;;
    esac
}

install_missing_system_dependencies() {
    local manager
    manager="$(detect_package_manager)"
    local missing_packages=()
    local missing_components=()

    add_package() {
        local name="$1" existing
        [ -n "$name" ] || return 0
        if [ "${#missing_packages[@]}" -gt 0 ]; then
            for existing in "${missing_packages[@]}"; do
                if [ "$existing" = "$name" ]; then
                    return 0
                fi
            done
        fi
        missing_packages+=("$name")
    }

    record_missing() {
        local dep="$1" package
        missing_components+=("$dep")
        package="$(system_package_for "$manager" "$dep")"
        add_package "$package"
    }

    local need_python=0
    local need_tk=0
    local need_venv=0
    local need_gio=0

    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        need_python=1
        record_missing python
    fi
    if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
        record_missing ffmpeg
    fi
    if ! command -v curl >/dev/null 2>&1; then
        record_missing curl
    fi
    if ! ca_certificates_available; then
        record_missing ca_certificates
    fi
    if ! command -v xdg-open >/dev/null 2>&1; then
        record_missing xdg_utils
    fi
    if ! command -v xdg-user-dir >/dev/null 2>&1; then
        record_missing xdg_user_dirs
    fi
    if ! command -v notify-send >/dev/null 2>&1; then
        record_missing notify
    fi
    if [ "$need_python" -eq 1 ] || ! system_gio_available; then
        need_gio=1
        record_missing gio
    fi

    if [ "$need_python" -eq 1 ]; then
        # Python yokken Tk/venv denetimi çalıştırılamaz; bu paketleri de birlikte kur.
        need_tk=1
        need_venv=1
        record_missing tk
        record_missing venv
    else
        if ! system_tkinter_available; then
            need_tk=1
            record_missing tk
        fi
        if ! "$PYTHON" -c "import venv, ensurepip" >/dev/null 2>&1; then
            need_venv=1
            record_missing venv
        fi
    fi

    if [ "${#missing_components[@]}" -eq 0 ]; then
        return 0
    fi
    if [ -z "$manager" ]; then
        echo "Uyarı: Paket yöneticisi bulunamadı; eksik sistem bileşenleri: ${missing_components[*]}" >&2
        return 0
    fi
    if [ "${#missing_packages[@]}" -eq 0 ]; then
        echo "Uyarı: Eksik sistem bileşenleri için paket adı bulunamadı: ${missing_components[*]}" >&2
        return 0
    fi

    echo "Eksik sistem paketleri kuruluyor: ${missing_packages[*]}"
    if install_system_packages "$manager" "${missing_packages[@]}"; then
        echo "Sistem paketleri kuruldu."
        hash -r
        prepare_local_tk
        if ! command -v "$PYTHON" >/dev/null 2>&1; then
            echo "Hata: Python paketi kuruldu ancak '$PYTHON' bulunamadı." >&2
            echo "Elle denetleyin: $(manual_package_command "$manager" "${missing_packages[@]}")" >&2
            return 1
        fi
        if [ "$need_tk" -eq 1 ] && ! system_tkinter_available; then
            echo "Hata: tk paketi kuruldu ancak sistem Tkinter hâlâ kullanılamıyor." >&2
            echo "Elle denetleyin: $(manual_package_command "$manager" "${missing_packages[@]}")" >&2
            return 1
        fi
        if [ "$need_venv" -eq 1 ] && ! "$PYTHON" -c "import venv, ensurepip" >/dev/null 2>&1; then
            echo "Hata: Python venv/ensurepip paketi kuruldu ancak hâlâ kullanılamıyor." >&2
            echo "Elle denetleyin: $(manual_package_command "$manager" "${missing_packages[@]}")" >&2
            return 1
        fi
        if [ "$need_gio" -eq 1 ] && ! system_gio_available; then
            echo "Uyarı: PyGObject (Gio) paketi kuruldu ancak '$PYTHON' ile yüklenemedi; yerel tepsi köprüsü pystray yedeğini kullanacak." >&2
        fi
    else
        echo "Hata: Sistem paketleri kurulamadı (yetki iptal edilmiş veya bağlantı/paket hatası)." >&2
        echo "Elle kurmak için: $(manual_package_command "$manager" "${missing_packages[@]}")" >&2
        return 1
    fi
    return 0
}

install_geckodriver() {
    if [ "${ABREK_SKIP_GECKODRIVER_INSTALL:-0}" = "1" ]; then
        return 0
    fi
    local existing
    existing="$(command -v geckodriver 2>/dev/null || true)"
    if [ -n "$existing" ] && "$existing" --version >/dev/null 2>&1; then
        return 0
    fi
    if [ -x "$HOME/.local/state/videoavci/bin/geckodriver" ] &&
        "$HOME/.local/state/videoavci/bin/geckodriver" --version >/dev/null 2>&1; then
        return 0
    fi
    local python="$PROJECT_DIR/.venv/bin/python"
    if [ ! -x "$python" ]; then
        python="$PYTHON"
    fi
    echo "Firefox hazır açma bileşeni (geckodriver) hazırlanıyor…"
    if PYTHONPATH="$PROJECT_DIR" "$python" -m core.firefox_ready --install-geckodriver; then
        echo "Geckodriver hazır."
    else
        echo "Uyarı: Geckodriver otomatik indirilemedi; Firefox'u hazır aç düğmesi ilk kullanımda yeniden deneyecek." >&2
    fi
    return 0
}

# Deno'yu resmî sürüm arşivinden indirip Python zipfile ile kullanıcı
# dizinine kurar. curl, wget veya Python urllib'den hangisi varsa yeterlidir;
# unzip/7z ya da curl zorunluluğu yoktur.
install_deno_release() {
    local python="$PROJECT_DIR/.venv/bin/python"
    if [ ! -x "$python" ]; then
        python="$PYTHON"
    fi
    if ! command -v "$python" >/dev/null 2>&1; then
        return 1
    fi

    local arch work version_file zip_file version url bin_dir
    arch="$(uname -m 2>/dev/null || printf 'unknown')"
    case "$arch" in
        x86_64|amd64) arch="x86_64" ;;
        aarch64|arm64) arch="aarch64" ;;
        *)
            echo "Uyarı: deno indirmesi bu mimari için desteklenmiyor: $arch" >&2
            return 1
            ;;
    esac

    work="$(mktemp -d "${TMPDIR:-/tmp}/abrek-deno.XXXXXX")" || return 1
    version_file="$work/release-latest.txt"
    zip_file="$work/deno.zip"
    sha_file="$work/deno.zip.sha256sum"
    if ! abrek_download_file "$python" "https://dl.deno.land/release-latest.txt" "$version_file" 30 64; then
        rm -rf "$work"
        return 1
    fi
    version=""
    IFS= read -r version _ < "$version_file" || true
    version="${version//$'\r'/}"
    version="${version//[[:space:]]/}"
    if [[ ! "$version" =~ ^v[0-9][0-9A-Za-z.+-]*$ ]]; then
        echo "Uyarı: deno sürüm bilgisi okunamadı." >&2
        rm -rf "$work"
        return 1
    fi
    url="https://dl.deno.land/release/${version}/deno-${arch}-unknown-linux-gnu.zip"
    if ! abrek_download_file "$python" "${url}.sha256sum" "$sha_file" 30 1024; then
        echo "Uyarı: deno SHA-256 özeti indirilemedi." >&2
        rm -rf "$work"
        return 1
    fi
    if ! abrek_download_file "$python" "$url" "$zip_file" 300 134217728; then
        rm -rf "$work"
        return 1
    fi

    bin_dir="$HOME/.deno/bin"
    mkdir -p "$bin_dir"
    if ! "$python" - "$zip_file" "$sha_file" "$bin_dir/deno" <<'PY'
import hashlib
import hmac
import os
import re
import sys
import zipfile
from pathlib import Path

archive_path = Path(sys.argv[1])
sha_path = Path(sys.argv[2])
target = Path(sys.argv[3])
MAX_MEMBERS = 1024
MAX_TOTAL_BYTES = 384 * 1024 * 1024
MAX_BINARY_BYTES = 256 * 1024 * 1024
temp = target.with_name(f".deno-{os.getpid()}.tmp")
try:
    sha_text = sha_path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"\b([0-9a-fA-F]{64})\b", sha_text)
    if not match:
        raise ValueError("SHA-256 özeti okunamadı")
    expected = match.group(1).lower()
    digest = hashlib.sha256()
    with archive_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if not hmac.compare_digest(digest.hexdigest(), expected):
        raise ValueError("SHA-256 doğrulaması başarısız")
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError("arşivde çok fazla öğe var")
        if sum(max(0, item.file_size) for item in infos) > MAX_TOTAL_BYTES:
            raise ValueError("arşiv açılmış boyutu üst sınırı aşıyor")
        member = next(
            (
                item
                for item in infos
                if not item.is_dir() and Path(item.filename).name == "deno"
            ),
            None,
        )
        if member is None:
            raise ValueError("arşivde deno çalıştırılabilir dosyası yok")
        if member.file_size > MAX_BINARY_BYTES:
            raise ValueError("deno ikili dosyası üst sınırı aşıyor")
        written = 0
        with archive.open(member) as source, temp.open("wb") as output:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_BINARY_BYTES:
                    raise ValueError("deno ikili dosyası üst sınırı aşıyor")
                output.write(chunk)
        if written <= 0:
            raise ValueError("deno ikili dosyası boş")
    os.chmod(temp, 0o755)
    os.replace(temp, target)
except Exception as exc:
    try:
        temp.unlink()
    except OSError:
        pass
    print(f"Deno arşivi doğrulanamadı veya açılamadı: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
    then
        rm -rf "$work"
        return 1
    fi
    rm -rf "$work"
    mkdir -p "$HOME/.local/bin"
    ln -sf "$bin_dir/deno" "$HOME/.local/bin/deno"
    hash -r
    return 0
}

install_js_runtime() {
    if [ "${ABREK_SKIP_JS_INSTALL:-0}" = "1" ]; then
        return 0
    fi
    local runtime
    for runtime in deno node bun qjs quickjs; do
        if command -v "$runtime" >/dev/null 2>&1; then
            return 0
        fi
    done
    if [ -x "$HOME/.deno/bin/deno" ] &&
        "$HOME/.deno/bin/deno" --version >/dev/null 2>&1; then
        mkdir -p "$HOME/.local/bin"
        ln -sf "$HOME/.deno/bin/deno" "$HOME/.local/bin/deno"
        hash -r
        return 0
    fi
    local python="$PROJECT_DIR/.venv/bin/python"
    if [ ! -x "$python" ]; then
        python="$PYTHON"
    fi
    if ! command -v curl >/dev/null 2>&1 &&
        ! command -v wget >/dev/null 2>&1 &&
        ! command -v "$python" >/dev/null 2>&1; then
        echo "Uyarı: JavaScript çalışma zamanı (deno/node) bulunamadı; indirme aracı (curl/wget/Python) yok." >&2
        return 0
    fi

    echo "JavaScript çalışma zamanı (deno) kuruluyor…"
    if install_deno_release; then
        if command -v deno >/dev/null 2>&1 &&
            deno --version >/dev/null 2>&1; then
            echo "JavaScript çalışma zamanı (deno) kuruldu."
        else
            echo "Uyarı: deno indirildi ancak çalıştırılamadı; YouTube için isteğe bağlıdır." >&2
        fi
    else
        echo "Uyarı: deno otomatik kurulamadı; YouTube için isteğe bağlıdır." >&2
    fi
    return 0
}

# Kurulum arayüzünün ve uygulamanın çalışması için sistem paketlerini,
# .venv ortamını, Tkinter'ı ve tüm Python paketlerini hazırlar.
bootstrap_environment() {
    if ! install_missing_system_dependencies; then
        return 1
    fi

    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        echo "Hata: Python 3 bulunamadı. Lütfen sistem paket yöneticinizle kurun." >&2
        return 1
    fi
    if ! abrek_python_version_ok "$PYTHON"; then
        echo "Hata: Python ${ABREK_MIN_PYTHON_VERSION} veya üzeri gerekli (bulunan: $("$PYTHON" --version 2>&1 || printf '%s' 'bilinmiyor'))." >&2
        echo "Lütfen Python'u güncelleyin: Arch/CachyOS: sudo pacman -S python • Debian/Ubuntu: sudo apt install python3" >&2
        return 1
    fi

    if [ ! -x "$PROJECT_DIR/.venv/bin/python" ] ||
        ! abrek_python_version_ok "$PROJECT_DIR/.venv/bin/python" ||
        ! "$PROJECT_DIR/.venv/bin/python" -c "import sys" >/dev/null 2>&1; then
        if [ -d "$PROJECT_DIR/.venv" ]; then
            echo "Sanal ortam bozuk veya eski Python sürümüyle kurulmuş; onarılıyor…"
            rm -rf "$PROJECT_DIR/.venv"
        else
            echo "Sanal ortam oluşturuluyor…"
        fi
        if ! "$PYTHON" -m venv --system-site-packages "$PROJECT_DIR/.venv"; then
            echo "Hata: Sanal ortam oluşturulamadı. Arch/CachyOS: sudo pacman -S python • Debian/Ubuntu: sudo apt install python3-venv" >&2
            return 1
        fi
    fi
    if ! abrek_python_version_ok "$PROJECT_DIR/.venv/bin/python" ||
        ! "$PROJECT_DIR/.venv/bin/python" -c "import sys" >/dev/null 2>&1; then
        echo "Hata: Sanal ortam oluşturulamadı. Python ${ABREK_MIN_PYTHON_VERSION}+ kurulumunuzu denetleyin." >&2
        return 1
    fi

    if ! "$PROJECT_DIR/.venv/bin/python" -c "import tkinter" >/dev/null 2>&1; then
        echo "Hata: Tkinter bulunamadı. Arch/CachyOS: sudo pacman -S tk • Debian/Ubuntu: sudo apt install python3-tk" >&2
        return 1
    fi

    local venv_python="$PROJECT_DIR/.venv/bin/python"
    local missing=""
    if ! missing="$(abrek_python_deps_check "$venv_python")"; then
        echo "Eksik Python bağımlılıkları: $missing"
        echo "Python bağımlılıkları kuruluyor…"
        if ! abrek_install_python_requirements "$venv_python" "$PROJECT_DIR/requirements.txt"; then
            echo "Hata: Python bağımlılıkları kurulamadı. İnternet bağlantınızı denetleyin." >&2
            return 1
        fi
        if ! missing="$(abrek_python_deps_check "$venv_python")"; then
            echo "Hata: Python bağımlılıkları hâlâ eksik: $missing" >&2
            return 1
        fi
    else
        echo "Python bağımlılıkları zaten kurulu."
    fi
    return 0
}

prepare_environment() {
    if ! bootstrap_environment; then
        return 1
    fi

    local venv_python="$PROJECT_DIR/.venv/bin/python"
    if ! PYTHONPATH="$PROJECT_DIR" "$venv_python" -c \
        "from core.binaries import find_ffmpeg; import sys; sys.exit(0 if find_ffmpeg() else 1)" \
        >/dev/null 2>&1; then
        echo "Hata: ffmpeg kullanılamıyor (sistem paketi ve gömülü imageio-ffmpeg yok)." >&2
        return 1
    fi

    install_js_runtime
    install_geckodriver
    return 0
}

if [ "$uninstall" -eq 1 ]; then
    rm -f "$APPS_DIR/videoavci.desktop" "$ICON_DIR/videoavci.png"
    rm -f "$(desktop_directory)/Abrek Download.desktop"
    DESKTOP_DIR="$(desktop_directory)"
    if [ -f "$DESKTOP_DIR/VideoAvci.desktop" ] && grep -q "$PROJECT_DIR/baslat.sh" "$DESKTOP_DIR/VideoAvci.desktop"; then
        rm -f "$DESKTOP_DIR/VideoAvci.desktop"
    fi
    refresh_caches
    echo "Abrek Download kısayolları kaldırıldı."
    echo "Ayarlar, indirme geçmişi ve indirilen dosyalar korundu."
    exit 0
fi

if [ "$bootstrap" -eq 1 ] && [ "$prepare" -eq 0 ]; then
    bootstrap_environment
fi

if [ "$prepare" -eq 1 ]; then
    prepare_environment
fi

if [ "$install_menu" -eq 1 ] || [ "$install_desktop" -eq 1 ]; then
    chmod +x "$PROJECT_DIR/baslat.sh" "$PROJECT_DIR/guncelle.sh" "$PROJECT_DIR/install.sh"
    if [ -f "$PROJECT_DIR/firefox-eklenti.sh" ]; then
        chmod +x "$PROJECT_DIR/firefox-eklenti.sh"
    fi
    if [ -f "$PROJECT_DIR/kurulum.sh" ]; then
        chmod +x "$PROJECT_DIR/kurulum.sh"
    fi
    if [ -f "$PROJECT_DIR/install-gui.sh" ]; then
        chmod +x "$PROJECT_DIR/install-gui.sh"
    fi
fi

if [ "$install_menu" -eq 1 ]; then
    mkdir -p "$APPS_DIR" "$ICON_DIR"
    cp "$PROJECT_DIR/assets/icon-256.png" "$ICON_DIR/videoavci.png"
    write_entry "$APPS_DIR/videoavci.desktop"
    echo "Abrek Download uygulama menüsüne eklendi."
fi

if [ "$install_desktop" -eq 1 ]; then
    DESKTOP_DIR="$(desktop_directory)"
    write_entry "$DESKTOP_DIR/Abrek Download.desktop"
    echo "Masaüstü kısayolu oluşturuldu: $DESKTOP_DIR/Abrek Download.desktop"
fi

if [ "$install_menu" -eq 1 ] || [ "$install_desktop" -eq 1 ]; then
    refresh_caches
    echo
    echo "Başlatmak için uygulama menüsünden Abrek Download'ı seçin veya:"
    echo "  $PROJECT_DIR/baslat.sh"
    echo
    echo "Tarayıcı eklentisi klasörü:"
    echo "  Brave / Chrome : $PROJECT_DIR/extension/chrome"
    echo "  Firefox        : $PROJECT_DIR/extension/firefox"
fi

if [ "$bootstrap" -eq 1 ] && [ "$prepare" -eq 0 ] && [ "$install_menu" -eq 0 ] && [ "$install_desktop" -eq 0 ]; then
    echo "Kurulum arayüzü ön hazırlığı tamamlandı."
fi

if [ "$prepare" -eq 1 ] && [ "$install_menu" -eq 0 ] && [ "$install_desktop" -eq 0 ]; then
    echo "Tüm bağımlılıklar hazır."
fi
