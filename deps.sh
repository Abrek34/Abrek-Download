# shellcheck shell=bash
# Abrek Download — ortak Python bağımlılık denetimi (betikler tarafından source edilir).
#
# Bu liste requirements.txt/requirements.lock (yt-dlp[default], requests[socks],
# imageio-ffmpeg, pystray, Pillow ve bunların getirdiği üst düzey modüller) ve
# core/installer.py içindeki REQUIRED_PYTHON_MODULES ile aynı tutulmalıdır.
# Testler (tests/test_installer.py) bunu denetler.
ABREK_PYTHON_MODULES="yt_dlp requests socks imageio_ffmpeg PIL pystray six Xlib brotli mutagen Cryptodome websockets yt_dlp_ejs"
# shellcheck disable=SC2034  # install.sh ve diğer betikler bu değişkeni kullanır
ABREK_MIN_PYTHON_VERSION="3.11"
ABREK_DEPS_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
ABREK_REQUIREMENTS_LOCK="${ABREK_REQUIREMENTS_LOCK:-$ABREK_DEPS_DIR/requirements.lock}"

# Verilen Python yorumlayıcısı en az 3.11 mi?
abrek_python_version_ok() {
    local python="$1"
    [ -n "$python" ] || return 1
    command -v "$python" >/dev/null 2>&1 || return 1
    "$python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

# Verilen Python yorumlayıcısında eksik modülleri veya kilitli sürümden
# sapan paketleri yazdırır. Tümü kilitli sürümlerdeyse çıktı vermeden 0,
# aksi halde sorunlu adları yazdırıp 1 döner.
# Kullanım: abrek_python_deps_check <python> [kilit-dosyası]
abrek_python_deps_check() {
    local python="$1"
    local lock="${2:-$ABREK_REQUIREMENTS_LOCK}"
    "$python" - "$ABREK_PYTHON_MODULES" "$lock" 2>&1 <<'PY'
import importlib.metadata as metadata
import importlib.util
import re
import sys
from pathlib import Path

required = sys.argv[1].split()
lock_path = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None
missing = [name for name in required if importlib.util.find_spec(name) is None]
if missing:
    print(" ".join(missing))
    raise SystemExit(1)
if lock_path is None or not lock_path.is_file():
    print(lock_path.name if lock_path is not None else "requirements.lock")
    raise SystemExit(1)
text = lock_path.read_text(encoding="utf-8")
logical = []
buffer = ""
for raw in text.splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    if line.endswith("\\"):
        buffer += line[:-1].strip() + " "
        continue
    logical.append((buffer + line).strip())
    buffer = ""
if buffer.strip():
    logical.append(buffer.strip())
pattern = re.compile(
    r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?==([A-Za-z0-9_.+!-]+)(?:\s*;(.*))?$"
)
pinned = []
for line in logical:
    head = re.split(r"\s+--hash=", line, maxsplit=1)[0].strip()
    match = pattern.match(head)
    if not match:
        continue
    name, version, _marker = match.groups()
    pinned.append((name, version))
if not pinned:
    print("requirements.lock")
    raise SystemExit(1)
mismatched = []
for name, expected in pinned:
    try:
        actual = metadata.version(name)
    except metadata.PackageNotFoundError:
        mismatched.append(f"{name}=={expected}")
        continue
    if actual != expected:
        mismatched.append(f"{name}=={expected}")
if mismatched:
    print(" ".join(mismatched))
    raise SystemExit(1)
PY
}

# Bağımlılıkları yalnızca SHA-256 ile kilitlenmiş requirements.lock
# dosyasından, izole pip ve yalnızca tekerlek (wheel) kullanarak kurar.
# Ek pip seçenekleri (ör. --upgrade) isteğe bağlı olarak aktarılır.
# Kullanım: abrek_install_python_requirements <venv-python> <requirements.txt> [pip seçenekleri...]
abrek_install_python_requirements() {
    local python="$1"
    local requirements="$2"
    shift 2
    local lock="${requirements%.txt}.lock"
    if [ ! -f "$lock" ] || [ -L "$lock" ] || [ ! -r "$lock" ]; then
        echo "Hata: Bağımlılık kilidi bulunamadı veya okunamadı: $lock" >&2
        return 1
    fi
    if ! "$python" -m pip --version >/dev/null 2>&1; then
        "$python" -m ensurepip --upgrade >/dev/null 2>&1 || true
    fi
    if ! "$python" -m pip --version >/dev/null 2>&1; then
        echo "Hata: pip bulunamadı. ./install.sh --prepare çalıştırın." >&2
        return 1
    fi
    "$python" -m pip --isolated install \
        --no-input --disable-pip-version-check --no-deps \
        --only-binary=:all: --require-hashes "$@" -r "$lock"
}

# Dosya boyutu isteğe bağlı üst sınırı aşıyor mu? Sınır yoksa başarılı sayılır.
abrek_file_within_limit() {
    local file="$1"
    local limit="$2"
    [ -f "$file" ] || return 1
    if [ -z "$limit" ]; then
        return 0
    fi
    [[ "$limit" =~ ^[0-9]+$ ]] || return 1
    local size=""
    if command -v wc >/dev/null 2>&1; then
        size="$(wc -c < "$file" 2>/dev/null || true)"
    elif command -v stat >/dev/null 2>&1; then
        size="$(stat -c '%s' -- "$file" 2>/dev/null || true)"
    elif command -v "${3:-python3}" >/dev/null 2>&1; then
        size="$("${3:-python3}" -c 'import os, sys; print(os.path.getsize(sys.argv[1]))' "$file" 2>/dev/null || true)"
    fi
    size="${size//[[:space:]]/}"
    [[ "$size" =~ ^[0-9]+$ ]] || return 1
    [ "$size" -le "$limit" ]
}

# Dosyayı sırasıyla curl, wget ve Python urllib ile indirmeyi dener.
# curl veya wget bulunmayan sistemlerde de çalışır. İsteğe bağlı bayt üst
# sınırı aşılırsa indirme reddedilir ve hedef dosya silinir.
# Kullanım: abrek_download_file <python> <url> <hedef> [azami_saniye] [azami_bayt]
abrek_download_file() {
    local python="$1"
    local url="$2"
    local dest="$3"
    local max_time="${4:-60}"
    local max_bytes="${5:-}"
    local status=127
    rm -f -- "$dest"

    if command -v curl >/dev/null 2>&1; then
        local -a curl_cmd=(curl --connect-timeout 15 --max-time "$max_time" -fsSL)
        if [[ "$max_bytes" =~ ^[0-9]+$ ]]; then
            curl_cmd+=(--max-filesize "$max_bytes")
        fi
        if "${curl_cmd[@]}" "$url" -o "$dest" &&
            abrek_file_within_limit "$dest" "$max_bytes" "$python"; then
            return 0
        else
            status=$?
            rm -f -- "$dest"
        fi
    fi
    if command -v wget >/dev/null 2>&1; then
        local -a wget_cmd=(wget -q -T 30 -t 2 -O - "$url")
        if command -v timeout >/dev/null 2>&1; then
            wget_cmd=(timeout "$max_time" "${wget_cmd[@]}")
        fi
        if [[ "$max_bytes" =~ ^[0-9]+$ ]]; then
            if command -v "$python" >/dev/null 2>&1; then
                if (
                    set -o pipefail
                    "${wget_cmd[@]}" |
                        "$python" -c '
import sys
from pathlib import Path

destination = Path(sys.argv[1])
limit = int(sys.argv[2])
total = 0
try:
    with destination.open("wb") as target:
        while True:
            chunk = sys.stdin.buffer.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError("dosya boyutu üst sınırı aşıldı")
            target.write(chunk)
except Exception as exc:
    try:
        destination.unlink()
    except OSError:
        pass
    print(f"İndirme hatası: {exc}", file=sys.stderr)
    raise SystemExit(1)
' "$dest" "$max_bytes"
                ); then
                    return 0
                else
                    status=$?
                    rm -f -- "$dest"
                fi
            fi
        else
            wget_cmd=(wget -q -T 30 -t 2 -O "$dest" "$url")
            if command -v timeout >/dev/null 2>&1; then
                wget_cmd=(timeout "$max_time" "${wget_cmd[@]}")
            fi
            if "${wget_cmd[@]}" &&
                abrek_file_within_limit "$dest" "$max_bytes" "$python"; then
                return 0
            else
                status=$?
                rm -f -- "$dest"
            fi
        fi
    fi
    if command -v "$python" >/dev/null 2>&1; then
        if "$python" - "$url" "$dest" "$max_time" "${max_bytes:-0}" <<'PY'
import sys
import time
import urllib.request
from pathlib import Path

url, dest, max_time = sys.argv[1], Path(sys.argv[2]), float(sys.argv[3])
try:
    max_bytes = int(sys.argv[4])
except (IndexError, ValueError):
    max_bytes = 0
deadline = time.monotonic() + max_time
request = urllib.request.Request(url, headers={"User-Agent": "Abrek-Download"})
total = 0
try:
    with urllib.request.urlopen(request, timeout=30) as response, dest.open("wb") as target:
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("indirme zaman aşımına uğradı")
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if max_bytes > 0 and total > max_bytes:
                raise ValueError("dosya boyutu üst sınırı aşıldı")
            target.write(chunk)
except Exception as exc:
    try:
        dest.unlink()
    except OSError:
        pass
    print(f"İndirme hatası: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
        then
            if abrek_file_within_limit "$dest" "$max_bytes" "$python"; then
                return 0
            fi
            rm -f -- "$dest"
            status=1
        else
            status=$?
        fi
    fi
    return "$status"
}
