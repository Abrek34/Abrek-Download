"""Kalıcı istatistik deposu (core.stats) testleri."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core.stats import StatsStore


class StatsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = Path(self.tempdir.name) / "stats.json"

    def test_records_completed_and_errors(self):
        store = StatsStore(self.path)
        now_value = datetime(2026, 12, 18, 12, 0).timestamp()
        store.record_completed(1024, now_value)
        store.record_completed(2048, now_value)
        store.record_error(now_value)
        summary = store.summary(now_value)
        self.assertEqual(summary["today_bytes"], 3072)
        self.assertEqual(summary["week_bytes"], 3072)
        self.assertEqual(summary["month_bytes"], 3072)
        self.assertEqual(summary["total_bytes"], 3072)
        self.assertEqual(summary["completed_total"], 2)
        self.assertEqual(summary["error_total"], 1)
        self.assertAlmostEqual(summary["success_rate"], 2 / 3, places=4)
        self.assertEqual(summary["daily"], [
            {"date": "2026-12-18", "bytes": 3072, "completed": 2, "errors": 1}
        ])

    def test_week_and_month_windows(self):
        store = StatsStore(self.path)
        now_value = datetime(2026, 12, 18, 12, 0).timestamp()
        old = (datetime(2026, 12, 18, 12, 0) - timedelta(days=10)).timestamp()
        store.record_completed(100, now_value)
        store.record_completed(50, old)
        summary = store.summary(now_value)
        self.assertEqual(summary["today_bytes"], 100)
        self.assertEqual(summary["week_bytes"], 100)
        self.assertEqual(summary["month_bytes"], 150)
        self.assertEqual(summary["total_bytes"], 150)

    def test_peak_speed_only_increases(self):
        store = StatsStore(self.path)
        self.assertTrue(store.record_speed(1000.0))
        self.assertFalse(store.record_speed(500.0))
        self.assertFalse(store.record_speed(0))
        self.assertFalse(store.record_speed(float("nan")))
        self.assertTrue(store.record_speed(2500.5))
        self.assertEqual(store.summary()["peak_speed"], 2500.5)

    def test_save_and_reload_persists_data(self):
        store = StatsStore(self.path)
        now_value = datetime(2026, 12, 18, 12, 0).timestamp()
        store.record_completed(4096, now_value)
        store.record_error(now_value)
        store.record_speed(12345.0)
        store.save()

        reloaded = StatsStore(self.path)
        summary = reloaded.summary(now_value)
        self.assertEqual(summary["total_bytes"], 4096)
        self.assertEqual(summary["completed_total"], 1)
        self.assertEqual(summary["error_total"], 1)
        self.assertEqual(summary["peak_speed"], 12345.0)

    def test_save_without_changes_does_not_create_file(self):
        store = StatsStore(self.path)
        store.save()
        self.assertFalse(self.path.exists())

    def test_corrupt_file_is_tolerated(self):
        self.path.write_text("{bozuk json", encoding="utf-8")
        store = StatsStore(self.path)
        self.assertEqual(store.summary()["total_bytes"], 0)
        self.path.write_text('{"days": {"gecersiz": {"bytes": 5}, "2026-12-18": {"bytes": "12", "completed": -3}}}', encoding="utf-8")
        store = StatsStore(self.path)
        store.save(force=True)
        reloaded = StatsStore(self.path)
        self.assertEqual(reloaded.summary()["total_bytes"], 0)
        self.assertEqual(reloaded.summary()["week_bytes"], 12)
        self.assertEqual(reloaded.summary()["week_completed"], 0)

    def test_old_days_are_pruned_on_save(self):
        old_key = (datetime.now().date() - timedelta(days=400)).isoformat()
        today_key = datetime.now().date().isoformat()
        self.path.write_text(
            (
                '{"days": {'
                f'"{old_key}": {{"bytes": 10, "completed": 1, "errors": 0}}, '
                f'"{today_key}": {{"bytes": 20, "completed": 1, "errors": 0}}'
                '}, "total_bytes": 30, "total_completed": 2}'
            ),
            encoding="utf-8",
        )
        store = StatsStore(self.path)
        store.save(force=True)
        reloaded = StatsStore(self.path)
        daily_dates = [item["date"] for item in reloaded.summary()["daily"]]
        self.assertIn(today_key, daily_dates)
        self.assertNotIn(old_key, daily_dates)


if __name__ == "__main__":
    unittest.main()
