#!/usr/bin/env bash
# Abrek Download bağımlılıklarını ve yt-dlp'yi günceller.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

PYTHON="${PYTHON:-python3}"

# shellcheck source=deps.sh
if [ ! -f "$PROJECT_DIR/deps.sh" ]; then
    echo "Hata: deps.sh bulunamadı: $PROJECT_DIR/deps.sh" >&2
    exit 1
fi
source "$PROJECT_DIR/deps.sh"

if ! abrek_python_version_ok "$PYTHON"; then
    echo "Hata: Python ${ABREK_MIN_PYTHON_VERSION}+ gerekli." >&2
    exit 1
fi

if [ ! -x ".venv/bin/python" ] || ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
    if [ -d ".venv" ]; then
        echo "Sanal ortam bozuk; onarılıyor…"
        rm -rf .venv
    fi
    if ! "$PYTHON" -m venv --system-site-packages .venv; then
        echo "Sanal ortam oluşturulamadı. ./install.sh --prepare çalıştırın." >&2
        exit 1
    fi
fi

if ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
    echo "Sanal ortam oluşturulamadı. Python kurulumunuzu denetleyin." >&2
    exit 1
fi

echo "Bağımlılıklar güncelleniyor…"
if ! abrek_install_python_requirements .venv/bin/python "$PROJECT_DIR/requirements.txt" --upgrade; then
    echo "Hata: Bağımlılıklar güncellenemedi. İnternet bağlantınızı denetleyin." >&2
    exit 1
fi
missing=""
if ! missing="$(abrek_python_deps_check .venv/bin/python)"; then
    echo "Hata: Güncelleme sonrası Python bağımlılıkları eksik: $missing" >&2
    exit 1
fi

VERSION="$(.venv/bin/python -c 'import yt_dlp; print(yt_dlp.version.__version__)')"
echo "Tamamlandı. yt-dlp sürümü: $VERSION"
