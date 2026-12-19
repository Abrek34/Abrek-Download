"""Yönetici geliştirmeleri: öncelik, SSRF, istatistik, tür klasörleme."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["ABREK_LANG"] = "tr"

from core.errors import PermanentDownloadError
from core.manager import DownloadManager
from core.models import DownloadTask
from core.netguard import BlockedUrlError
from core.stats import StatsStore


def bare_manager(tempdir: str, **config) -> DownloadManager:
    manager = DownloadManager.__new__(DownloadManager)
    manager.lock = threading.RLock()
    manager.tasks = {}
    manager.captures = []
    manager.controllers = {}
    manager.active_ids = set()
    manager.threads = {}
    manager.pause_requested = set()
    manager.cancel_requested = set()
    manager._wake = threading.Event()
    manager._last_save = 0.0
    manager._shutting_down = False
    manager._finish_action_done = True
    manager._snapshot_cache = None
    manager._snapshot_cache_time = 0.0
    values = {
        "download_dir": tempdir,
        "default_quality": "best",
        "history_limit": 200,
        "auto_retry": False,
        "shutdown_on_finish": "none",
        "max_concurrent": 2,
        "allow_local_network": False,
        "organize_by_type": False,
        **config,
    }
    manager.config = SimpleNamespace(
        download_dir=Path(tempdir),
        get=lambda key, default=None: values.get(key, default),
    )
    manager._cleanup_parts = mock.Mock()
    manager._prepare_av_pair = mock.Mock()
    return manager


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.manager = bare_manager(self.tempdir.name)
        self.manager._save_locked = mock.Mock()

    def test_set_priority_validates_and_updates(self):
        task = DownloadTask(url="https://site.test/a.mp4")
        self.manager.tasks[task.id] = task
        self.assertTrue(self.manager.set_priority(task.id, "HIGH"))
        self.assertEqual(task.priority, "high")
        self.assertFalse(self.manager.set_priority(task.id, "acil"))
        self.assertEqual(task.priority, "high")
        self.assertFalse(self.manager.set_priority("yok", "low"))

    def test_add_url_accepts_priority_and_rejects_invalid(self):
        with mock.patch(
            "core.netguard._resolve_host", return_value=["93.184.216.34"]
        ):
            task, duplicate = self.manager.add_url(
                "https://site.test/a.mp4", priority="high"
            )
            self.assertFalse(duplicate)
            self.assertEqual(task.priority, "high")
            low, _ = self.manager.add_url(
                "https://site.test/b.mp4", priority="gecersiz"
            )
            self.assertEqual(low.priority, "normal")

    def test_add_url_blocks_private_network_by_default(self):
        with self.assertRaises(BlockedUrlError):
            self.manager.add_url("http://192.168.1.20/video.mp4")
        with self.assertRaises(BlockedUrlError):
            self.manager.add_url("http://127.0.0.1:8765/video.mp4")
        self.assertEqual(self.manager.tasks, {})

    def test_add_url_allows_private_network_when_enabled(self):
        manager = bare_manager(self.tempdir.name, allow_local_network=True)
        manager._save_locked = mock.Mock()
        task, _duplicate = manager.add_url("http://192.168.1.20/video.mp4")
        self.assertEqual(task.url, "http://192.168.1.20/video.mp4")

    def test_add_urls_counts_blocked_as_invalid(self):
        with mock.patch(
            "core.netguard._resolve_host", return_value=["93.184.216.34"]
        ):
            added, duplicate, invalid = self.manager.add_urls(
                [
                    "https://site.test/ok.mp4",
                    "http://10.0.0.5/private.mp4",
                    "ftp://site.test/a.mp4",
                ]
            )
        self.assertEqual((added, duplicate, invalid), (1, 0, 2))

    def test_add_capture_blocks_private_network(self):
        with self.assertRaises(BlockedUrlError):
            self.manager.add_capture(
                {"url": "http://169.254.169.254/latest/meta-data/", "kind": "direct"}
            )

    def test_task_snapshot_has_priority_label(self):
        task = DownloadTask(url="https://site.test/a.mp4", priority="high")
        snapshot = task.snapshot()
        self.assertEqual(snapshot["priority"], "high")
        self.assertEqual(snapshot["priority_label"], "Yüksek")

    def test_task_from_dict_normalizes_priority(self):
        task = DownloadTask.from_dict({"url": "https://x.test/a.mp4", "priority": "acil"})
        self.assertEqual(task.priority, "normal")
        restored = DownloadTask.from_dict(
            DownloadTask(url="https://x.test/a.mp4", priority="low").to_dict()
        )
        self.assertEqual(restored.priority, "low")


class StatsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        for name, filename in (
            ("QUEUE_FILE", "queue.json"),
            ("CAPTURES_FILE", "captures.json"),
        ):
            patcher = mock.patch(
                f"core.manager.{name}", Path(self.tempdir.name) / filename
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_stats_includes_persistent_summary(self):
        manager = bare_manager(self.tempdir.name)
        store = StatsStore(Path(self.tempdir.name) / "stats.json")
        store.record_completed(2048)
        store.record_error()
        store.record_speed(5000.0)
        manager.stats_store = store
        result = manager.stats()
        self.assertEqual(result["today_bytes"], 2048)
        self.assertEqual(result["peak_speed"], 5000.0)
        self.assertEqual(result["completed_total"], 1)
        self.assertEqual(result["error_total"], 1)
        self.assertIn("daily", result)
        self.assertIn("completed", result)

    def test_completed_task_updates_stats_store(self):
        manager = bare_manager(self.tempdir.name, allow_local_network=True)
        store = StatsStore(Path(self.tempdir.name) / "stats.json")
        manager.stats_store = store
        task = DownloadTask(url="https://site.test/watch/1", kind="page", status="downloading")
        manager.tasks[task.id] = task
        manager.active_ids.add(task.id)
        output = Path(self.tempdir.name) / "done.mp4"
        output.write_bytes(b"media")
        manager._run_primary = lambda *_args: str(output)
        manager._run_task(task.id)
        self.assertEqual(store.summary()["completed_total"], 1)
        self.assertEqual(store.summary()["total_bytes"], len(b"media"))

    def test_failed_task_updates_error_stat(self):
        manager = bare_manager(self.tempdir.name, allow_local_network=True)
        store = StatsStore(Path(self.tempdir.name) / "stats.json")
        manager.stats_store = store
        task = DownloadTask(url="https://site.test/watch/1", kind="page", status="downloading")
        manager.tasks[task.id] = task
        manager.active_ids.add(task.id)
        manager._run_primary = mock.Mock(
            side_effect=PermanentDownloadError("HTTP 404", code="http_404")
        )
        manager._should_try_fallback = mock.Mock(return_value=False)
        manager._run_task(task.id)
        self.assertEqual(store.summary()["error_total"], 1)

    def test_task_error_and_log_tail_mask_sensitive_urls(self):
        manager = bare_manager(self.tempdir.name, allow_local_network=True)
        task = DownloadTask(url="https://site.test/a.mp4", kind="direct", status="downloading")
        manager.tasks[task.id] = task
        manager.active_ids.add(task.id)
        manager._run_primary = mock.Mock(
            side_effect=PermanentDownloadError(
                "https://cdn.test/video.mp4?token=GIZLI&sig=IMZA 404",
                code="http_404",
            )
        )
        manager._should_try_fallback = mock.Mock(return_value=False)
        manager._run_task(task.id)
        self.assertNotIn("GIZLI", task.error)
        self.assertNotIn("IMZA", task.error)

        manager._log_callback(task.id)(
            "Probe: https://cdn.test/video.mp4?token=GIZLI&x=1"
        )
        self.assertNotIn("GIZLI", task.log_tail)
        self.assertIn("x=1", task.log_tail)


class OrganizeDownloadsTests(unittest.TestCase):
    def test_disabled_setting_leaves_file_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory)
            file_path = Path(directory) / "clip.mp4"
            file_path.write_bytes(b"video")
            self.assertEqual(manager._organize_download(str(file_path)), str(file_path))
            self.assertTrue(file_path.exists())

    def test_enabled_moves_by_type_and_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory, organize_by_type=True)
            file_path = Path(directory) / "clip.mp4"
            file_path.write_bytes(b"video")
            sidecar = Path(str(file_path) + ".sha256")
            sidecar.write_text("abc  clip.mp4\n", encoding="utf-8")
            moved = Path(manager._organize_download(str(file_path)))
            self.assertEqual(moved.parent, Path(directory).resolve() / "Video")
            self.assertTrue(moved.is_file())
            self.assertFalse(file_path.exists())
            self.assertTrue(Path(str(moved) + ".sha256").is_file())

    def test_existing_target_gets_unique_name(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory, organize_by_type=True)
            video_dir = Path(directory) / "Video"
            video_dir.mkdir()
            (video_dir / "clip.mp4").write_bytes(b"old")
            file_path = Path(directory) / "clip.mp4"
            file_path.write_bytes(b"new")
            moved = Path(manager._organize_download(str(file_path)))
            self.assertNotEqual(moved.name, "clip.mp4")
            self.assertEqual((video_dir / "clip.mp4").read_bytes(), b"old")
            self.assertEqual(moved.read_bytes(), b"new")

    def test_file_in_subfolder_is_not_moved(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory, organize_by_type=True)
            nested = Path(directory) / "kendi_klasorum"
            nested.mkdir()
            file_path = nested / "clip.mp4"
            file_path.write_bytes(b"video")
            self.assertEqual(manager._organize_download(str(file_path)), str(file_path))
            self.assertTrue(file_path.exists())

    def test_organize_ignores_unknown_extensions_as_other(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory, organize_by_type=True)
            file_path = Path(directory) / "belge.xyz"
            file_path.write_bytes(b"data")
            moved = Path(manager._organize_download(str(file_path)))
            self.assertEqual(moved.parent.name, "Other")


class SnapshotCacheTests(unittest.TestCase):
    def test_set_priority_invalidates_snapshot_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = bare_manager(directory)
            manager._save_locked = mock.Mock()
            task = DownloadTask(url="https://site.test/a.mp4")
            manager.tasks[task.id] = task
            manager.snapshot()
            self.assertIsNotNone(manager._snapshot_cache)
            manager.set_priority(task.id, "high")
            self.assertIsNone(manager._snapshot_cache)



class UpdateYtdlpTests(unittest.TestCase):
    def _call_update(self, manager):
        done = threading.Event()
        results = []

        def callback(ok, message):
            results.append((ok, message))
            done.set()

        manager.update_ytdlp(callback)
        self.assertTrue(done.wait(5), "update_ytdlp geri çağrısı gelmedi")
        return results[0]

    def test_update_uses_hash_locked_wheels_with_sanitized_env_and_redacts_output(self):
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            lock = root / "requirements.lock"
            lock.write_text(
                "yt-dlp[default]==2026.12.12 \\\n"
                f"    --hash=sha256:{'0' * 64}\n",
                encoding="utf-8",
            )
            manager = bare_manager(tempdir)
            manager._ytdlp_version_cache = "eski"
            completed = SimpleNamespace(
                returncode=0,
                stdout="ok Authorization: Bearer COKGIZLI",
                stderr="",
            )
            with mock.patch("core.manager.PROJECT_DIR", root), mock.patch(
                "core.manager.subprocess.run", return_value=completed
            ) as run, mock.patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": "http://127.0.0.1:9999",
                    "HTTPS_PROXY": "http://127.0.0.1:9999",
                    "ALL_PROXY": "socks5://127.0.0.1:9999",
                    "PIP_INDEX_URL": "https://kotu.example/simple",
                    "PIP_TRUSTED_HOST": "kotu.example",
                },
            ):
                ok, output = self._call_update(manager)

            self.assertTrue(ok)
            self.assertEqual(manager._ytdlp_version_cache, None)
            self.assertNotIn("COKGIZLI", output)
            self.assertIn("Authorization: ***", output)
            command = run.call_args.args[0]
            self.assertEqual(
                command,
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "--isolated",
                    "install",
                    "--no-input",
                    "--disable-pip-version-check",
                    "--no-deps",
                    "--only-binary=:all:",
                    "--require-hashes",
                    "--upgrade",
                    "-r",
                    str(lock),
                ],
            )
            env = run.call_args.kwargs["env"]
            for key in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "PIP_INDEX_URL",
                "PIP_TRUSTED_HOST",
            ):
                self.assertNotIn(key, env)
            self.assertEqual(env["PIP_CONFIG_FILE"], os.devnull)
            self.assertEqual(env["PIP_NO_INPUT"], "1")
            self.assertEqual(env["PIP_DISABLE_PIP_VERSION_CHECK"], "1")
            self.assertNotIn("YOUTUBE_DL_SKIP_PYTHON_CHECK", env)

    def test_update_failure_keeps_cache_and_redacts_error(self):
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            (root / "requirements.lock").write_text(
                "yt-dlp[default]==2026.12.12\n", encoding="utf-8"
            )
            manager = bare_manager(tempdir)
            manager._ytdlp_version_cache = "eski"
            failed = SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="Hata: https://user:parola@cdn.test/a?token=GIZLI",
            )
            with mock.patch("core.manager.PROJECT_DIR", root), mock.patch(
                "core.manager.subprocess.run", return_value=failed
            ):
                ok, output = self._call_update(manager)
            self.assertFalse(ok)
            self.assertEqual(manager._ytdlp_version_cache, "eski")
            self.assertNotIn("parola", output)
            self.assertNotIn("GIZLI", output)

    def test_update_rejects_missing_or_symlinked_lock_without_running_pip(self):
        for case in ("missing", "symlink", "oversize"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tempdir:
                root = Path(tempdir)
                if case == "symlink":
                    target = root / "real.lock"
                    target.write_text(
                        "yt-dlp[default]==2026.12.12\n", encoding="utf-8"
                    )
                    (root / "requirements.lock").symlink_to(target)
                elif case == "oversize":
                    (root / "requirements.lock").write_bytes(
                        b"x" * (2 * 1024 * 1024 + 1)
                    )
                manager = bare_manager(tempdir)
                manager._ytdlp_version_cache = "eski"
                with mock.patch("core.manager.PROJECT_DIR", root), mock.patch(
                    "core.manager.subprocess.run"
                ) as run:
                    ok, output = self._call_update(manager)
                self.assertFalse(ok)
                run.assert_not_called()
                self.assertEqual(manager._ytdlp_version_cache, "eski")
                self.assertTrue(output)

    def test_update_redacts_exception_message(self):
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            (root / "requirements.lock").write_text(
                "yt-dlp[default]==2026.12.12\n", encoding="utf-8"
            )
            manager = bare_manager(tempdir)
            with mock.patch("core.manager.PROJECT_DIR", root), mock.patch(
                "core.manager.subprocess.run",
                side_effect=RuntimeError("Cookie: gizli=COKGIZLI"),
            ):
                ok, output = self._call_update(manager)
            self.assertFalse(ok)
            self.assertNotIn("COKGIZLI", output)
            self.assertIn("Cookie: ***", output)


if __name__ == "__main__":
    unittest.main()
