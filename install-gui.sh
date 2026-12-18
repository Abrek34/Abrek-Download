#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Abrek Download — GUI installer launcher (source tree)
#
# Tkinter kurulum arayüzünü (install_gui.py) açar. Eksik sistem araçları,
# Tkinter, .venv veya Python paketleri varsa install.sh --bootstrap ile
# hazırlar. Grafik oturum yoksa terminal kurulumuna (install.sh) düşer.
#
# Kullanım:
#   bash install-gui.sh                 # GUI kurulum sihirbazını aç
#   bash install-gui.sh --detect        # ortam denetimini JSON olarak yazdır
#   bash install-gui.sh --version       # sürümü yazdır
#   bash install-gui.sh --help          # yardım
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"

# Kullanıcı düzeyinde kurulan araçları (deno vb.) bulabilmek için.
export PATH="$HOME/.local/bin:$PATH"

# shellcheck source=deps.sh
if [ ! -f "$ROOT/deps.sh" ]; then
    echo "Hata: deps.sh bulunamadı: $ROOT/deps.sh" >&2
    exit 1
fi
source "$ROOT/deps.sh"

# Tanılama/sürüm/yardım seçenekleri ortamı değiştirmez; sistem Python'u
# yeterlidir (install_gui.py bu modlarda Tkinter yüklemez).
cli_only=0
for arg in "$@"; do
    case "$arg" in
        --detect|--help|-h|--version|-V) cli_only=1 ;;
    esac
done

if [ "$cli_only" -eq 1 ]; then
    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        echo "Hata: Python 3 bulunamadı. Kurulum için: bash \"$ROOT/install.sh\" --bootstrap" >&2
        exit 1
    fi
    exec "$PYTHON" "$ROOT/install_gui.py" "$@"
fi

# Tk sisteme kurulu değilse isteğe bağlı yerel Tk paketini kullan.
prepare_local_tk() {
    if "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
        return 0
    fi
    local root
    for root in "${ABREK_TK_ROOT:-}" "$HOME/.local/opt/tk" "$ROOT/.tk"; do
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

# Terminal kurulumu kullanıcı olarak çalışır; yönetici izni yalnızca paket
# kurulumu için install.sh içindeki run_as_root tarafından istenir.
terminal_install() {
    echo "Terminal kurulumuna geçiliyor…" >&2
    exec bash "$ROOT/install.sh" --all --prepare
}

run_bootstrap() {
    if ! bash "$ROOT/install.sh" --bootstrap; then
        return 1
    fi
    # Yeni kurulan sistem komutlarını (python3 vb.) önbelleğe takılmadan bul.
    hash -r
    return 0
}

# Grafik oturum yoksa terminal kurulumuna geç.
if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    echo "Grafik oturumu bulunamadı (DISPLAY / WAYLAND_DISPLAY boş)." >&2
    terminal_install
fi

# Python 3 veya Tkinter yoksa sistem paketlerini ve ortamı hazırla.
ensure_gui_runtime() {
    if ! command -v "$PYTHON" >/dev/null 2>&1 ||
        ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
        echo "Python 3 / Tkinter eksik; sistem bağımlılıkları hazırlanıyor…" >&2
        if ! run_bootstrap; then
            echo "Hata: Kurulum ön koşulları kurulamadı." >&2
            echo "Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
            exit 1
        fi
        hash -r
        prepare_local_tk
    fi
    if ! command -v "$PYTHON" >/dev/null 2>&1; then
        echo "Hata: python3 bulunamadı." >&2
        echo "Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
        exit 1
    fi
    if ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
        echo "Hata: Tkinter bulunamadı." >&2
        echo "Arch/CachyOS: sudo pacman -S tk • Debian/Ubuntu: sudo apt install python3-tk" >&2
        echo "Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
        exit 1
    fi
}
ensure_gui_runtime

# Sanal ortamı hazırla; oluşturulamazsa eksik sistem paketlerini kurup yeniden dene.
ensure_venv() {
    local venv_python="$ROOT/.venv/bin/python"
    if [ -x "$venv_python" ] && "$venv_python" -c "import sys" >/dev/null 2>&1; then
        return 0
    fi
    if [ -d "$ROOT/.venv" ]; then
        echo "Sanal ortam bozuk; onarılıyor…"
        rm -rf "$ROOT/.venv"
    else
        echo "Sanal ortam hazırlanıyor…"
    fi
    if ! "$PYTHON" -m venv --system-site-packages "$ROOT/.venv" ||
        ! "$venv_python" -c "import sys" >/dev/null 2>&1; then
        rm -rf "$ROOT/.venv"
        echo "Sanal ortam doğrudan oluşturulamadı; sistem bağımlılıkları hazırlanıyor…" >&2
        if ! run_bootstrap; then
            echo "Hata: Sanal ortam oluşturulamadı." >&2
            echo "Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
            exit 1
        fi
    fi
    if [ ! -x "$venv_python" ] || ! "$venv_python" -c "import sys" >/dev/null 2>&1; then
        echo "Hata: Sanal ortam oluşturulamadı. Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
        exit 1
    fi
}
ensure_venv

venv_python="$ROOT/.venv/bin/python"
if ! abrek_python_deps_check "$venv_python" >/dev/null 2>&1; then
    echo "Python bağımlılıkları kuruluyor…"
    if ! abrek_install_python_requirements "$venv_python" "$ROOT/requirements.txt"; then
        echo "Python bağımlılıkları doğrudan kurulamadı; kurulum ön hazırlığı deneniyor…" >&2
        if ! run_bootstrap; then
            echo "Hata: Python bağımlılıkları kurulamadı." >&2
            echo "Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
            exit 1
        fi
    fi
    if ! abrek_python_deps_check "$venv_python" >/dev/null 2>&1; then
        echo "Hata: Python bağımlılıkları eksik. Terminalden çalıştırın: bash \"$ROOT/install.sh\" --all --prepare" >&2
        exit 1
    fi
fi

exec "$venv_python" "$ROOT/install_gui.py" "$@"
