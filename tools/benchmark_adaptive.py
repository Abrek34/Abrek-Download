#!/usr/bin/env python3
"""Adaptif bağlantı/parça ayarlarını kontrollü yerel sunucuyla ölçer.

Örnek:
    python3 tools/benchmark_adaptive.py --size-mib 1024 \
        --connections 1,2,4,8 --cap-mbps 100 --latency-ms 0

Sunucu yapay (seyrek) bir dosyayı HTTP Range ile sunar; her bağlantıya
isteğe bağlı gecikme ve hız sınırı uygular. Gerçek ``DirectDownloader``
çalıştırılır, ardından dosya silinir. Varsayılan 1 GiB ölçüm birkaç on
saniye sürer ve /tmp üzerinde geçici alan kullanır.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import direct  # noqa: E402
from core.direct import DirectDownloader  # noqa: E402

os.environ.setdefault("ABREK_LANG", "tr")

ETAG = '"abrek-benchmark-v1"'
LAST_MODIFIED = "Wed, 01 Jan 2025 00:00:00 GMT"


class SyntheticRangeServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, media_path: Path, total: int, cap_bps: float, latency_s: float):
        super().__init__(("127.0.0.1", 0), SyntheticRangeHandler)
        self.media_path = media_path
        self.total = total
        self.cap_bps = max(0.0, float(cap_bps))
        self.latency_s = max(0.0, float(latency_s))
        self.lock = threading.Lock()
        self.request_count = 0
        self.range_requests = 0
        self.bytes_served = 0

    def reset_stats(self) -> None:
        with self.lock:
            self.request_count = 0
            self.range_requests = 0
            self.bytes_served = 0

    def note_request(self, range_header: str | None) -> None:
        with self.lock:
            self.request_count += 1
            if range_header:
                self.range_requests += 1

    def note_bytes(self, amount: int) -> None:
        with self.lock:
            self.bytes_served += amount


class SyntheticRangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: SyntheticRangeServer

    def log_message(self, fmt: str, *args) -> None:
        return

    def _wait_latency(self) -> None:
        if self.server.latency_s > 0:
            time.sleep(self.server.latency_s)

    def _parse_range(self, header: str | None) -> tuple[int, int] | None:
        if not header or not header.startswith("bytes="):
            return None
        try:
            raw = header.split("=", 1)[1].split(",", 1)[0].strip()
            start_text, end_text = raw.split("-", 1)
            start = int(start_text) if start_text else 0
            end = int(end_text) if end_text else self.server.total - 1
        except (ValueError, IndexError):
            return None
        start = max(0, min(start, self.server.total - 1))
        end = max(start, min(end, self.server.total - 1))
        return start, end

    def do_HEAD(self) -> None:
        self.server.note_request(None)
        self._wait_latency()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(self.server.total))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", ETAG)
        self.send_header("Last-Modified", LAST_MODIFIED)
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()

    def do_GET(self) -> None:
        range_header = self.headers.get("Range")
        self.server.note_request(range_header)
        self._wait_latency()
        parsed = self._parse_range(range_header)
        if parsed is None:
            start, end = 0, self.server.total - 1
            self.send_response(200)
        else:
            start, end = parsed
            self.send_response(206)
            self.send_header(
                "Content-Range", f"bytes {start}-{end}/{self.server.total}"
            )
        length = max(0, end - start + 1)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", ETAG)
        self.send_header("Last-Modified", LAST_MODIFIED)
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if length <= 0:
            return
        cap_bps = self.server.cap_bps
        chunk_size = 256 * 1024
        sent = 0
        started = time.monotonic()
        try:
            with self.server.media_path.open("rb") as media:
                media.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = media.read(min(chunk_size, remaining))
                    if not chunk:
                        # Seyrek dosya sınırının ötesi: sıfırlarla tamamla.
                        chunk = b"\x00" * min(chunk_size, remaining)
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    remaining -= len(chunk)
                    self.server.note_bytes(len(chunk))
                    if cap_bps > 0:
                        delay = sent / cap_bps - (time.monotonic() - started)
                        if delay > 0:
                            time.sleep(delay)
        except (BrokenPipeError, ConnectionResetError):
            return


class BenchConfig:
    def __init__(self, download_dir: Path, connections: int):
        self.download_dir = Path(download_dir)
        self._values = {
            "connections": int(connections),
            "speed_limit_kbps": 0,
            "allow_local_network": True,
            "verify_integrity": False,
            "proxy": "",
            "cookies_file": "",
            "cookies_browser": "none",
        }

    def get(self, key: str, default=None):
        return self._values.get(key, default)


def run_case(
    media_path: Path,
    total: int,
    workdir: Path,
    configured: int,
    cap_bps: float,
    latency_s: float,
) -> dict:
    server = SyntheticRangeServer(media_path, total, cap_bps, latency_s)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/benchmark-{total}.bin"
    case_dir = Path(tempfile.mkdtemp(prefix="case-", dir=str(workdir)))
    old_parts = direct.PARTS_DIR
    direct.PARTS_DIR = case_dir / "parts"
    output = ""
    try:
        config = BenchConfig(case_dir / "out", configured)
        task = SimpleNamespace(
            id=f"bench-{configured}-{int(cap_bps)}-{int(latency_s * 1000)}",
            url=url,
            title="benchmark",
            referer="",
        )
        chunk_sizes: set[int] = set()
        speeds: list[float] = []
        logs: list[str] = []
        started = time.monotonic()
        downloader = DirectDownloader(
            task,
            config,
            progress_cb=lambda _d, _t, _p, speed, _eta: speeds.append(float(speed or 0)),
            status_cb=lambda _status, _message: None,
            title_cb=lambda _title, _filename, _total: None,
            log_cb=logs.append,
        )
        original_chunk = downloader._adaptive_chunk_size

        def tracked_chunk() -> int:
            size = original_chunk()
            chunk_sizes.add(int(size))
            return size

        downloader._adaptive_chunk_size = tracked_chunk  # type: ignore[method-assign]
        server.reset_stats()
        output = downloader.run()
        elapsed = max(0.001, time.monotonic() - started)
        size = Path(output).stat().st_size
        if size != total:
            raise RuntimeError(f"Boyut uyuşmazlığı: {size} != {total}")
        with server.lock:
            request_count = server.request_count
            range_requests = server.range_requests
            bytes_served = server.bytes_served
        return {
            "size_mib": round(total / (1024 * 1024), 1),
            "cap_mbps_per_connection": round(cap_bps * 8 / 1_000_000, 1),
            "latency_ms": round(latency_s * 1000, 1),
            "configured_connections": configured,
            "chosen_segments": len(downloader.segments),
            "probe_latency_ms": round(downloader.probe_latency * 1000, 1),
            "elapsed_s": round(elapsed, 3),
            "throughput_mbps": round(size * 8 / 1_000_000 / elapsed, 1),
            "http_requests": request_count,
            "range_requests": range_requests,
            "bytes_served": bytes_served,
            "adaptive_chunk_kib": sorted(round(value / 1024) for value in chunk_sizes),
            "peak_speed_mbps": round(max(speeds or [0.0]) * 8 / 1_000_000, 1),
        }
    finally:
        direct.PARTS_DIR = old_parts
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if output:
            try:
                Path(output).unlink(missing_ok=True)
                Path(output + ".sha256").unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(case_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-mib", type=int, default=1024)
    parser.add_argument("--connections", default="1,2,4,8")
    parser.add_argument(
        "--cap-mbps",
        type=float,
        default=100.0,
        help="bağlantı başına hız sınırı (Mbit/sn); 0 = sınırsız",
    )
    parser.add_argument("--latency-ms", type=float, default=0.0)
    parser.add_argument("--workdir", default="/tmp/opencode/abrek-adaptive-bench")
    args = parser.parse_args(argv)

    total = max(1, int(args.size_mib)) * 1024 * 1024
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    media_path = workdir / f"synthetic-{total}.bin"
    # Seyrek dosya: 1 GiB kaynak için gerçek disk alanı harcanmaz.
    with media_path.open("wb") as handle:
        handle.truncate(total)
    cap_bps = max(0.0, float(args.cap_mbps)) * 1_000_000 / 8.0
    latency_s = max(0.0, float(args.latency_ms)) / 1000.0
    connections = [int(value) for value in args.connections.split(",") if value.strip()]
    try:
        for configured in connections:
            result = run_case(
                media_path,
                total,
                workdir,
                configured,
                cap_bps,
                latency_s,
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
