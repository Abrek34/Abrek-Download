#!/usr/bin/env bash
# Abrek Download kurulum arayüzünü başlatır.
# Tüm ön koşul ve bağımlılık hazırlığı install-gui.sh üzerinden yapılır.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$PROJECT_DIR/install-gui.sh" "$@"
