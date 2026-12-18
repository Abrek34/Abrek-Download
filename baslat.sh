#!/usr/bin/env bash
# Abrek Download'yı başlatır; sanal ortam yoksa kurar.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

PYTHON="${PYTHON:-python3}"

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

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "Python 3 bulunamadı. Lütfen python kurun." >&2
    exit 1
fi

if [ ! -x ".venv/bin/python" ] || ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
    if [ -d ".venv" ]; then
        echo "Sanal ortam bozuk; onarılıyor…"
        rm -rf .venv
    else
        echo "Sanal ortam oluşturuluyor…"
    fi
    "$PYTHON" -m venv --system-site-packages .venv
fi

if ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
    echo "Sanal ortam oluşturulamadı. Python kurulumunuzu denetleyin." >&2
    exit 1
fi

if ! .venv/bin/python -c "import tkinter" >/dev/null 2>&1; then
    echo "Tkinter bulunamadı. Kurulumu çalıştırın: ./install.sh --prepare" >&2
    echo "Arch/CachyOS için: sudo pacman -S tk" >&2
    exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    echo "Bilgi: Sistemde ffmpeg/ffprobe yok; gömülü ffmpeg (imageio-ffmpeg) kullanılacak." >&2
fi

JS_RUNTIME=""
for runtime in deno node bun qjs quickjs; do
    if command -v "$runtime" >/dev/null 2>&1; then
        JS_RUNTIME="$runtime"
        break
    fi
done
if [ -z "$JS_RUNTIME" ]; then
    echo "Uyarı: YouTube için JavaScript çalışma zamanı (deno/node) bulunamadı." >&2
    echo "Kurmak için: ./install.sh --prepare" >&2
fi

missing=""
if ! missing="$(abrek_python_deps_check .venv/bin/python)"; then
    echo "Eksik Python bağımlılıkları: $missing"
    echo "Bağımlılıklar kuruluyor…"
    if ! abrek_install_python_requirements .venv/bin/python "$PROJECT_DIR/requirements.txt"; then
        echo "Hata: Python bağımlılıkları kurulamadı. ./install.sh --prepare çalıştırın." >&2
        exit 1
    fi
    if ! missing="$(abrek_python_deps_check .venv/bin/python)"; then
        echo "Hata: Python bağımlılıkları hâlâ eksik: $missing" >&2
        exit 1
    fi
fi

exec .venv/bin/python app.py "$@"
