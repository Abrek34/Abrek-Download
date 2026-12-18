"""Kalıcı indirme istatistikleri: günlük/haftalık/aylık toplamlar ve oranlar."""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .utils import atomic_write_json, load_json

HISTORY_DAYS = 120


def _today_key(now_value: float | None = None) -> str:
    stamp = time.time() if now_value is None else float(now_value)
    return datetime.fromtimestamp(stamp).date().isoformat()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return max(0.0, number)


class StatsStore:
    """İndirme geçmişine ait kalıcı sayaçları güvenli biçimde tutar."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._dirty = False
        self.data: dict[str, Any] = {
            "days": {},
            "peak_speed": 0.0,
            "total_completed": 0,
            "total_errors": 0,
            "total_bytes": 0,
        }
        loaded = load_json(self.path, {})
        if isinstance(loaded, dict):
            days = loaded.get("days")
            if isinstance(days, dict):
                clean_days: dict[str, dict[str, int]] = {}
                for key, value in days.items():
                    if not isinstance(value, dict):
                        continue
                    try:
                        date.fromisoformat(str(key))
                    except ValueError:
                        continue
                    clean_days[str(key)] = {
                        "bytes": _as_int(value.get("bytes")),
                        "completed": _as_int(value.get("completed")),
                        "errors": _as_int(value.get("errors")),
                    }
                self.data["days"] = clean_days
            self.data["peak_speed"] = _as_float(loaded.get("peak_speed"))
            self.data["total_completed"] = _as_int(loaded.get("total_completed"))
            self.data["total_errors"] = _as_int(loaded.get("total_errors"))
            self.data["total_bytes"] = _as_int(loaded.get("total_bytes"))

    # ------------------------------------------------------------- kayıtlar
    def _day_locked(self, key: str) -> dict[str, int]:
        days = self.data["days"]
        day = days.get(key)
        if day is None:
            day = {"bytes": 0, "completed": 0, "errors": 0}
            days[key] = day
        return day

    def record_completed(self, size: int, now_value: float | None = None) -> None:
        amount = max(0, _as_int(size))
        with self._lock:
            key = _today_key(now_value)
            day = self._day_locked(key)
            day["bytes"] += amount
            day["completed"] += 1
            self.data["total_bytes"] += amount
            self.data["total_completed"] += 1
            self._dirty = True

    def record_error(self, now_value: float | None = None) -> None:
        with self._lock:
            key = _today_key(now_value)
            day = self._day_locked(key)
            day["errors"] += 1
            self.data["total_errors"] += 1
            self._dirty = True

    def record_speed(self, speed: float) -> bool:
        """En yüksek hızı günceller; rekor kırıldıysa True döner."""
        value = _as_float(speed)
        if value <= 0:
            return False
        with self._lock:
            if value <= float(self.data.get("peak_speed") or 0.0):
                return False
            self.data["peak_speed"] = value
            self._dirty = True
            return True

    def save(self, force: bool = False) -> None:
        with self._lock:
            if not self._dirty and not force:
                return
            days = self.data.get("days") or {}
            cutoff = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
            self.data["days"] = {
                key: value for key, value in days.items() if key >= cutoff
            }
            snapshot = {
                "days": {key: dict(value) for key, value in self.data["days"].items()},
                "peak_speed": float(self.data.get("peak_speed") or 0.0),
                "total_completed": int(self.data.get("total_completed") or 0),
                "total_errors": int(self.data.get("total_errors") or 0),
                "total_bytes": int(self.data.get("total_bytes") or 0),
            }
            self._dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, snapshot)
        except OSError:
            with self._lock:
                self._dirty = True

    # --------------------------------------------------------------- özet
    def summary(self, now_value: float | None = None) -> dict[str, Any]:
        stamp = time.time() if now_value is None else float(now_value)
        today = datetime.fromtimestamp(stamp).date()
        today_key = today.isoformat()
        week_start = (today - timedelta(days=6)).isoformat()
        month_start = (today - timedelta(days=29)).isoformat()
        with self._lock:
            days = {
                key: dict(value) for key, value in (self.data.get("days") or {}).items()
            }
            total_completed = int(self.data.get("total_completed") or 0)
            total_errors = int(self.data.get("total_errors") or 0)
            peak_speed = float(self.data.get("peak_speed") or 0.0)
            total_bytes = int(self.data.get("total_bytes") or 0)

        def total_for(predicate) -> tuple[int, int, int]:
            data_bytes = completed = errors = 0
            for key, value in days.items():
                if predicate(key):
                    data_bytes += int(value.get("bytes") or 0)
                    completed += int(value.get("completed") or 0)
                    errors += int(value.get("errors") or 0)
            return data_bytes, completed, errors

        today_bytes, _today_completed, _ = total_for(lambda key: key == today_key)
        week_bytes, week_completed, week_errors = total_for(lambda key: key >= week_start)
        month_bytes, month_completed, month_errors = total_for(lambda key: key >= month_start)
        attempts = total_completed + total_errors
        success_rate = (total_completed / attempts) if attempts else 0.0
        return {
            "today_bytes": today_bytes,
            "week_bytes": week_bytes,
            "month_bytes": month_bytes,
            "total_bytes": total_bytes,
            "completed_total": total_completed,
            "error_total": total_errors,
            "success_rate": round(success_rate, 4),
            "peak_speed": peak_speed,
            "week_completed": week_completed,
            "week_errors": week_errors,
            "month_completed": month_completed,
            "month_errors": month_errors,
            "daily": [
                {"date": key, **value}
                for key, value in sorted(days.items())
                if key >= month_start
            ],
        }
