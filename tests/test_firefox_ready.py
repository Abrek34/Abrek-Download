"""Firefox'u eklenti hazır açan yardımcı testleri."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from core import firefox_ready as fr


def make_xpi_bytes(addon_id: str, *, signed: bool = True) -> bytes:
    buffer = io.BytesIO()
    manifest = {
        "manifest_version": 2,
        "name": "Test Add-on",
        "version": "1.0",
        "browser_specific_settings": {"gecko": {"id": addon_id}},
    }
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        if signed:
            archive.writestr("META-INF/manifest.mf", b"Manifest-Version: 1.0\n")
            archive.writestr("META-INF/mozilla.sf", b"Signature-Version: 1.0\n")
            archive.writestr("META-INF/mozilla.rsa", b"signature")
    return buffer.getvalue()


def make_zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)
    return buffer.getvalue()


def make_geckodriver_tar(version: str = "0.37.1", *, extra_members: int = 0) -> bytes:
    buffer = io.BytesIO()
    script = f"#!/bin/sh\necho 'geckodriver {version}'\n".encode()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("geckodriver")
        info.size = len(script)
        info.mode = 0o755
        archive.addfile(info, io.BytesIO(script))
        for index in range(extra_members):
            data = b"x"
            extra = tarfile.TarInfo(f"extra-{index}.txt")
            extra.size = len(data)
            archive.addfile(extra, io.BytesIO(data))
    return buffer.getvalue()


class FirefoxReadyDiscoveryTests(unittest.TestCase):
    def test_find_firefox_honours_environment(self):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "firefox"
            binary.write_text(
                "#!/bin/sh\necho 'Mozilla Firefox 999.0'\n",
                encoding="utf-8",
            )
            binary.chmod(0o755)
            with mock.patch.dict(os.environ, {"ABREK_FIREFOX": str(binary)}):
                self.assertEqual(fr.find_firefox(), str(binary))

    def test_find_firefox_rejects_broken_binary(self):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "firefox"
            binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            binary.chmod(0o755)
            with (
                mock.patch.dict(os.environ, {"ABREK_FIREFOX": str(binary)}),
                mock.patch.object(fr.shutil, "which", return_value=""),
            ):
                self.assertEqual(fr.find_firefox(), "")

    def test_find_geckodriver_honours_environment(self):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "geckodriver"
            binary.write_text(
                "#!/bin/sh\necho 'geckodriver 9.9.9'\n",
                encoding="utf-8",
            )
            binary.chmod(0o755)
            with mock.patch.dict(os.environ, {"ABREK_GECKODRIVER": str(binary)}):
                self.assertEqual(fr.find_geckodriver(), str(binary))

    def test_asset_name_supports_common_architectures(self):
        with mock.patch.object(fr.platform, "machine", return_value="x86_64"):
            self.assertEqual(fr._asset_name(), "linux64")
        with mock.patch.object(fr.platform, "machine", return_value="aarch64"):
            self.assertEqual(fr._asset_name(), "linux-aarch64")
        with mock.patch.object(fr.platform, "machine", return_value="riscv64"):
            with self.assertRaises(RuntimeError):
                fr._asset_name()

    def test_download_url_is_pinned_to_known_version(self):
        with (
            mock.patch.object(fr.platform, "machine", return_value="x86_64"),
            mock.patch.object(
                fr.urllib.request,
                "urlopen",
                side_effect=AssertionError("GitHub API sorgulanmamalı"),
            ),
        ):
            url = fr.geckodriver_download_url(timeout=0.01)
        self.assertEqual(
            url,
            "https://github.com/mozilla/geckodriver/releases/download/"
            "v0.37.1/geckodriver-v0.37.1-linux64.tar.gz",
        )

    def test_download_geckodriver_accepts_expected_version(self):
        payload = make_geckodriver_tar("0.37.1")
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "geckodriver"
            messages: list[str] = []
            with (
                mock.patch.object(fr, "_state_dirs"),
                mock.patch.object(fr, "geckodriver_archive_sha256", return_value=digest),
                mock.patch.object(
                    fr.urllib.request, "urlopen", return_value=io.BytesIO(payload)
                ),
            ):
                path = fr.download_geckodriver(
                    target=target, progress=messages.append
                )
            self.assertEqual(path, str(target))
            self.assertTrue(target.is_file())
            self.assertTrue(os.access(target, os.X_OK))
            self.assertTrue(any("0.37.1" in message for message in messages))

    def test_geckodriver_archive_hashes_are_pinned_per_asset(self):
        with mock.patch.object(fr.platform, "machine", return_value="x86_64"):
            self.assertEqual(
                fr.geckodriver_archive_sha256(),
                "e815130ea95983e162ae91843b48d3a3ce991735635fce83a647afde21e09f7e",
            )
        with mock.patch.object(fr.platform, "machine", return_value="aarch64"):
            self.assertEqual(
                fr.geckodriver_archive_sha256(),
                "8fd90b951422fbad5b56539fb344dff66eb3f986d615d8d6fde9f1f62dad610c",
            )

    def test_download_geckodriver_rejects_checksum_mismatch_before_extract(self):
        payload = make_geckodriver_tar("0.37.1")
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "geckodriver"
            with (
                mock.patch.object(fr, "_state_dirs"),
                mock.patch.object(
                    fr, "geckodriver_archive_sha256", return_value="0" * 64
                ),
                mock.patch.object(
                    fr.urllib.request, "urlopen", return_value=io.BytesIO(payload)
                ),
                mock.patch.object(
                    fr.tarfile,
                    "open",
                    side_effect=AssertionError("özet uyuşmazlığında arşiv açılmamalı"),
                ),
            ):
                with self.assertRaises(RuntimeError) as context:
                    fr.download_geckodriver(target=target)
            self.assertIn("SHA-256", str(context.exception))
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_download_geckodriver_rejects_wrong_version(self):
        payload = make_geckodriver_tar("0.99.0")
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "geckodriver"
            with (
                mock.patch.object(fr, "_state_dirs"),
                mock.patch.object(fr, "geckodriver_archive_sha256", return_value=digest),
                mock.patch.object(
                    fr.urllib.request, "urlopen", return_value=io.BytesIO(payload)
                ),
            ):
                with self.assertRaises(RuntimeError) as context:
                    fr.download_geckodriver(target=target)
            self.assertIn("0.37.1", str(context.exception))
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_download_geckodriver_rejects_oversized_archive(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "geckodriver"
            with (
                mock.patch.object(fr, "_state_dirs"),
                mock.patch.object(fr, "GECKODRIVER_MAX_ARCHIVE_BYTES", 8),
                mock.patch.object(
                    fr,
                    "geckodriver_archive_sha256",
                    return_value=hashlib.sha256(b"x" * 9).hexdigest(),
                ),
                mock.patch.object(
                    fr.urllib.request,
                    "urlopen",
                    return_value=io.BytesIO(b"x" * 9),
                ),
            ):
                with self.assertRaises(RuntimeError):
                    fr.download_geckodriver(target=target)
            self.assertFalse(target.exists())

    def test_download_geckodriver_rejects_too_many_members(self):
        payload = make_geckodriver_tar("0.37.1", extra_members=2)
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "geckodriver"
            with (
                mock.patch.object(fr, "_state_dirs"),
                mock.patch.object(fr, "geckodriver_archive_sha256", return_value=digest),
                mock.patch.object(fr, "GECKODRIVER_MAX_MEMBERS", 1),
                mock.patch.object(
                    fr.urllib.request, "urlopen", return_value=io.BytesIO(payload)
                ),
            ):
                with self.assertRaises(RuntimeError):
                    fr.download_geckodriver(target=target)
            self.assertFalse(target.exists())

    def test_free_port_and_pid_checks(self):
        port = fr._free_port()
        self.assertGreater(port, 0)
        self.assertLess(port, 65536)
        self.assertTrue(fr._pid_alive(os.getpid()))
        self.assertFalse(fr._pid_alive(99999999))

    def test_stop_process_terminates_whole_process_group(self):
        with (
            mock.patch.object(fr, "_pid_alive", side_effect=[True, False]),
            mock.patch.object(fr.os, "killpg") as killpg,
        ):
            fr._stop_process(12345)
        killpg.assert_called_once_with(12345, 15)


class FirefoxReadyPackageTests(unittest.TestCase):
    def test_build_xpi_packages_manifest_and_scripts(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root)
            source = project / "extension" / "firefox"
            source.mkdir(parents=True)
            (source / "manifest.json").write_text(
                '{"manifest_version": 3, "name": "Abrek", "version": "1.0"}',
                encoding="utf-8",
            )
            (source / "background.js").write_text("// arka plan\n", encoding="utf-8")

            xpi = fr.build_xpi(project)

            self.assertEqual(xpi, project / "dist" / "Abrek-Download-firefox.xpi")
            with zipfile.ZipFile(xpi) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {"manifest.json", "background.js"},
                )
            # Symlink'ler XPI'ye alınmaz.
            outside = project / "outside.txt"
            outside.write_text("gizli", encoding="utf-8")
            (source / "link.txt").symlink_to(outside)
            xpi = fr.build_xpi(project)
            with zipfile.ZipFile(xpi) as archive:
                self.assertNotIn("link.txt", archive.namelist())
                self.assertNotIn("gizli", archive.read("manifest.json").decode("utf-8"))


class FirefoxAdblockTests(unittest.TestCase):
    def test_download_adblock_extension_validates_and_caches_xpi(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        payload = make_xpi_bytes(spec["id"])
        requested: list[str] = []

        def fake_urlopen(request, timeout=0):
            requested.append(request.full_url)
            return io.BytesIO(payload)

        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / spec["filename"]
            messages: list[str] = []
            with mock.patch.object(
                fr.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                path = fr.download_adblock_extension(
                    spec, target=target, progress=messages.append
                )
            self.assertEqual(path, str(target))
            self.assertEqual(len(requested), 1)
            self.assertIn(f"/{spec['slug']}/", requested[0])
            self.assertEqual(fr._xpi_addon_info(target), (spec["id"], True))
            self.assertTrue(any("indiriliyor" in message for message in messages))

    def test_download_adblock_extension_rejects_wrong_or_unsigned_xpi(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[1]
        for payload in (
            make_xpi_bytes("baska@addon.test"),
            make_xpi_bytes(spec["id"], signed=False),
        ):
            with self.subTest(payload_size=len(payload)):
                with tempfile.TemporaryDirectory() as root:
                    target = Path(root) / spec["filename"]
                    with (
                        mock.patch.object(
                            fr.urllib.request,
                            "urlopen",
                            return_value=io.BytesIO(payload),
                        ),
                        self.assertRaises(RuntimeError),
                    ):
                        fr.download_adblock_extension(spec, target=target)
                    self.assertFalse(target.exists())
                    self.assertEqual(list(Path(root).iterdir()), [])

    def test_xpi_info_requires_manifest_and_signature_pair(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        manifest = json.dumps(
            {
                "manifest_version": 2,
                "browser_specific_settings": {"gecko": {"id": spec["id"]}},
            }
        ).encode()
        cases = {
            "rsa_without_sf": [
                ("manifest.json", manifest),
                ("META-INF/manifest.mf", b"Manifest-Version: 1.0\n"),
                ("META-INF/mozilla.rsa", b"signature"),
            ],
            "sf_without_rsa": [
                ("manifest.json", manifest),
                ("META-INF/manifest.mf", b"Manifest-Version: 1.0\n"),
                ("META-INF/mozilla.sf", b"Signature-Version: 1.0\n"),
            ],
            "missing_manifest_mf": [
                ("manifest.json", manifest),
                ("META-INF/mozilla.sf", b"Signature-Version: 1.0\n"),
                ("META-INF/mozilla.rsa", b"signature"),
            ],
        }
        with tempfile.TemporaryDirectory() as root:
            for name, entries in cases.items():
                with self.subTest(case=name):
                    path = Path(root) / f"{name}.xpi"
                    path.write_bytes(make_zip_bytes(entries))
                    addon_id, signed = fr._xpi_addon_info(path)
                    self.assertFalse(signed)
                    self.assertIn(addon_id, ("", spec["id"]))

    def test_xpi_info_rejects_path_traversal_and_duplicate_entries(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        manifest = json.dumps(
            {
                "manifest_version": 2,
                "browser_specific_settings": {"gecko": {"id": spec["id"]}},
            }
        ).encode()
        signed_entries = [
            ("manifest.json", manifest),
            ("META-INF/manifest.mf", b"Manifest-Version: 1.0\n"),
            ("META-INF/mozilla.sf", b"Signature-Version: 1.0\n"),
            ("META-INF/mozilla.rsa", b"signature"),
        ]
        cases = {
            "parent_traversal": signed_entries + [("../evil.txt", b"x")],
            "absolute_path": signed_entries + [("/etc/passwd", b"x")],
            "backslash": signed_entries + [("..\\evil.txt", b"x")],
            "duplicate_manifest": signed_entries + [("manifest.json", manifest)],
        }
        with tempfile.TemporaryDirectory() as root:
            for name, entries in cases.items():
                with self.subTest(case=name):
                    path = Path(root) / f"{name}.xpi"
                    path.write_bytes(make_zip_bytes(entries))
                    self.assertEqual(fr._xpi_addon_info(path), ("", False))

    def test_xpi_info_rejects_too_many_members_and_oversized_manifest(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        manifest = json.dumps(
            {
                "manifest_version": 2,
                "browser_specific_settings": {"gecko": {"id": spec["id"]}},
            }
        ).encode()
        entries = [
            ("manifest.json", manifest),
            ("META-INF/manifest.mf", b"Manifest-Version: 1.0\n"),
            ("META-INF/mozilla.sf", b"Signature-Version: 1.0\n"),
            ("META-INF/mozilla.rsa", b"signature"),
        ]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "valid.xpi"
            path.write_bytes(make_zip_bytes(entries))
            self.assertEqual(fr._xpi_addon_info(path), (spec["id"], True))
            with mock.patch.object(fr, "XPI_MAX_MEMBERS", 2):
                self.assertEqual(fr._xpi_addon_info(path), ("", False))
            with mock.patch.object(fr, "XPI_MAX_MANIFEST_BYTES", 4):
                self.assertEqual(fr._xpi_addon_info(path), ("", False))
            with mock.patch.object(fr, "XPI_MAX_UNCOMPRESSED_BYTES", 4):
                self.assertEqual(fr._xpi_addon_info(path), ("", False))

    def test_download_adblock_extension_rejects_oversized_response(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        payload = make_xpi_bytes(spec["id"])
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / spec["filename"]
            with (
                mock.patch.object(fr, "FIREFOX_ADBLOCK_MAX_BYTES", 4),
                mock.patch.object(
                    fr.urllib.request, "urlopen", return_value=io.BytesIO(payload)
                ),
                self.assertRaises(RuntimeError),
            ):
                fr.download_adblock_extension(spec, target=target)
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_ensure_adblock_xpis_downloads_once_then_uses_cache(self):
        specs = fr.ADBLOCK_EXTENSION_SPECS
        payloads = {
            spec["slug"]: make_xpi_bytes(spec["id"]) for spec in specs
        }
        calls: list[str] = []

        def fake_urlopen(request, timeout=0):
            calls.append(request.full_url)
            for spec in specs:
                if f"/{spec['slug']}/" in request.full_url:
                    return io.BytesIO(payloads[spec["slug"]])
            raise AssertionError(request.full_url)

        with tempfile.TemporaryDirectory() as root:
            adblock_dir = Path(root) / "addons"
            with (
                mock.patch.object(fr, "FIREFOX_ADBLOCK_DIR", adblock_dir),
                mock.patch.object(
                    fr.urllib.request, "urlopen", side_effect=fake_urlopen
                ),
            ):
                first = fr.ensure_adblock_xpis()
                second = fr.ensure_adblock_xpis()

            self.assertEqual(
                [spec["slug"] for spec, _ in first],
                [spec["slug"] for spec in specs],
            )
            self.assertEqual(
                [path for _, path in first],
                [adblock_dir / spec["filename"] for spec in specs],
            )
            self.assertEqual(
                [path for _, path in second],
                [adblock_dir / spec["filename"] for spec in specs],
            )
            self.assertEqual(len(calls), len(specs))
            for _, path in first:
                self.assertTrue(path.is_file())

    def test_ensure_adblock_xpis_uses_stale_cache_when_offline(self):
        spec = fr.ADBLOCK_EXTENSION_SPECS[0]
        with tempfile.TemporaryDirectory() as root:
            adblock_dir = Path(root) / "addons"
            adblock_dir.mkdir()
            target = adblock_dir / spec["filename"]
            target.write_bytes(make_xpi_bytes(spec["id"]))
            old = fr.time.time() - fr.FIREFOX_ADBLOCK_MAX_AGE - 60
            os.utime(target, (old, old))
            messages: list[str] = []

            with (
                mock.patch.object(fr, "FIREFOX_ADBLOCK_DIR", adblock_dir),
                mock.patch.object(
                    fr.urllib.request,
                    "urlopen",
                    side_effect=OSError("internet yok"),
                ),
                self.assertLogs("videoavci.firefox_ready", level="WARNING"),
            ):
                prepared = fr.ensure_adblock_xpis(progress=messages.append)

            self.assertEqual(len(prepared), 1)
            self.assertEqual(prepared[0][0]["slug"], spec["slug"])
            self.assertEqual(prepared[0][1], target)
            self.assertTrue(target.exists())
            self.assertTrue(any("önbellek" in message for message in messages))
            self.assertEqual(
                sorted(path.name for path in adblock_dir.iterdir()),
                [spec["filename"]],
            )


class FirefoxReadyFocusTests(unittest.TestCase):
    def test_focus_existing_accepts_active_session_status(self):
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path == "/status":
                # Geckodriver açık oturumda ready=false döndürür.
                return {"value": {"ready": False, "message": "Session already started"}}
            if method == "GET" and path == "/session/sid-1/window":
                return {"value": "handle-1"}
            return {"value": None}

        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-1",
            "addon": "addon@test",
        }
        with (
            mock.patch.object(fr, "_pid_alive", return_value=True),
            mock.patch.object(fr, "_http_json", side_effect=fake_http),
        ):
            self.assertEqual(fr._focus_existing(state), "addon@test")

        self.assertIn(
            ("POST", "/session/sid-1/window", {"handle": "handle-1"}),
            calls,
        )

    def test_cleanup_stale_state_does_not_kill_reused_pid(self):
        state = {"pid": 12345, "port": 4444, "session_id": "sid-1", "addon": "a"}
        with (
            mock.patch.object(fr, "_load_state", return_value=state),
            mock.patch.object(fr, "_is_geckodriver_pid", return_value=False),
            mock.patch.object(fr, "_stop_process") as stop_process,
            mock.patch.object(fr, "_clear_state") as clear_state,
        ):
            fr._cleanup_stale_state()
        stop_process.assert_not_called()
        clear_state.assert_called_once()


class FirefoxReadyLaunchTests(unittest.TestCase):
    def _patches(
        self,
        stack: contextlib.ExitStack,
        root: Path,
        fake_http,
        fake_process,
        adblock_xpis=(),
    ):
        stack.enter_context(mock.patch.object(fr, "READY_LOG", root / "firefox-ready.log"))
        stack.enter_context(mock.patch.object(fr, "READY_STATE", root / "firefox-ready.json"))
        stack.enter_context(mock.patch.object(fr, "GECKODRIVER_DIR", root / "bin"))
        stack.enter_context(mock.patch.object(fr, "_load_state", return_value={}))
        stack.enter_context(mock.patch.object(fr, "_focus_existing", return_value=""))
        stack.enter_context(mock.patch.object(fr, "find_firefox", return_value="/usr/bin/firefox"))
        stack.enter_context(mock.patch.object(fr, "ensure_geckodriver", return_value="/tmp/geckodriver"))
        stack.enter_context(mock.patch.object(fr, "build_xpi", return_value=root / "test.xpi"))
        stack.enter_context(
            mock.patch.object(
                fr, "ensure_adblock_xpis", return_value=list(adblock_xpis)
            )
        )
        stack.enter_context(mock.patch.object(fr, "_free_port", return_value=4567))
        stack.enter_context(mock.patch.object(fr.subprocess, "Popen", return_value=fake_process))
        stack.enter_context(mock.patch.object(fr, "_http_json", side_effect=fake_http))
        stack.enter_context(mock.patch.object(fr, "_state_dirs"))
        stack.enter_context(mock.patch.object(fr, "_rotate_log"))
        stack.enter_context(mock.patch.object(fr, "_watch_browser_process"))

    def test_watcher_clears_only_its_own_state(self):
        class FinishedProcess:
            def wait(self):
                return 0

        with (
            mock.patch.object(
                fr, "_load_state", return_value={"session_id": "sid-1"}
            ),
            mock.patch.object(fr, "_clear_state") as clear_state,
        ):
            fr._watch_browser_process(FinishedProcess(), "sid-1")
        clear_state.assert_called_once()

        with (
            mock.patch.object(
                fr, "_load_state", return_value={"session_id": "sid-2"}
            ),
            mock.patch.object(fr, "_clear_state") as clear_state,
        ):
            fr._watch_browser_process(FinishedProcess(), "sid-1")
        clear_state.assert_not_called()

    def test_launch_installs_temporary_addon_and_saves_state(self):
        class FakeProcess:
            pid = 424242

            def poll(self):
                return None

        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path == "/status":
                return {"value": {"ready": True}}
            if path == "/session":
                return {"value": {"sessionId": "sid-1"}}
            if path.endswith("/moz/addon/install"):
                return {"value": "addon@test"}
            return {"value": None}

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                self._patches(stack, root_path, fake_http, FakeProcess())
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "addon@test")
        self.assertTrue(
            any(
                method == "POST"
                and path == "/session/sid-1/moz/addon/install"
                and payload == {"path": str(root_path / "test.xpi"), "temporary": True}
                for method, path, payload in calls
            )
        )
        self.assertTrue(
            any(
                method == "POST"
                and path == "/session/sid-1/url"
                and payload == {"url": "about:newtab"}
                for method, path, payload in calls
            )
        )
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["pid"], 424242)
        self.assertEqual(saved["session_id"], "sid-1")
        self.assertEqual(saved["addon"], "addon@test")
        self.assertEqual(saved["blockers"], [])

    def test_launch_installs_adblockers_in_same_firefox_session(self):
        class FakeProcess:
            pid = 424244

            def poll(self):
                return None

        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        install_results = {
            "test.xpi": "videoavci@local",
            ub_spec["filename"]: ub_spec["id"],
            adguard_spec["filename"]: adguard_spec["id"],
        }
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path == "/status":
                return {"value": {"ready": True}}
            if path == "/session":
                return {"value": {"sessionId": "sid-3"}}
            if path.endswith("/moz/addon/install"):
                filename = Path(payload["path"]).name
                return {"value": install_results[filename]}
            return {"value": None}

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            adblock_xpis = [
                (ub_spec, Path("/tmp") / ub_spec["filename"]),
                (adguard_spec, Path("/tmp") / adguard_spec["filename"]),
            ]
            with contextlib.ExitStack() as stack:
                self._patches(
                    stack,
                    root_path,
                    fake_http,
                    FakeProcess(),
                    adblock_xpis=adblock_xpis,
                )
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "videoavci@local")
        installs = [
            payload
            for method, path, payload in calls
            if method == "POST" and path.endswith("/moz/addon/install")
        ]
        self.assertEqual(
            installs,
            [
                {"path": str(root_path / "test.xpi"), "temporary": True},
                {"path": str(Path("/tmp") / ub_spec["filename"]), "temporary": True},
                {"path": str(Path("/tmp") / adguard_spec["filename"]), "temporary": True},
            ],
        )
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["addon"], "videoavci@local")
        self.assertEqual(saved["blockers"], [ub_spec["id"], adguard_spec["id"]])

    def test_launch_continues_when_adblocker_install_fails(self):
        class FakeProcess:
            pid = 424245

            def poll(self):
                return None

        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS

        def fake_http(method, port, path, payload=None, timeout=30.0):
            if path == "/status":
                return {"value": {"ready": True}}
            if path == "/session":
                return {"value": {"sessionId": "sid-4"}}
            if path.endswith("/moz/addon/install"):
                filename = Path(payload["path"]).name
                if filename == ub_spec["filename"]:
                    raise RuntimeError("geçersiz paket")
                if filename == adguard_spec["filename"]:
                    return {"value": adguard_spec["id"]}
                return {"value": "videoavci@local"}
            return {"value": None}

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            adblock_xpis = [
                (ub_spec, Path("/tmp") / ub_spec["filename"]),
                (adguard_spec, Path("/tmp") / adguard_spec["filename"]),
            ]
            with contextlib.ExitStack() as stack:
                self._patches(
                    stack,
                    root_path,
                    fake_http,
                    FakeProcess(),
                    adblock_xpis=adblock_xpis,
                )
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                with self.assertLogs("videoavci.firefox_ready", level="WARNING"):
                    addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "videoavci@local")
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["addon"], "videoavci@local")
        self.assertEqual(saved["blockers"], [adguard_spec["id"]])

    def test_existing_session_without_blockers_installs_missing_addons(self):
        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-9",
            "addon": "videoavci@local",
        }
        installs: list[dict | None] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            if path.endswith("/moz/addon/install"):
                installs.append(payload)
                filename = Path(payload["path"]).name
                if filename == ub_spec["filename"]:
                    return {"value": ub_spec["id"]}
                if filename == adguard_spec["filename"]:
                    return {"value": adguard_spec["id"]}
            raise AssertionError((method, path, payload))

        adblock_xpis = [
            (ub_spec, Path("/tmp") / ub_spec["filename"]),
            (adguard_spec, Path("/tmp") / adguard_spec["filename"]),
        ]
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                self._patches(
                    stack,
                    root_path,
                    fake_http,
                    mock.Mock(),
                    adblock_xpis=adblock_xpis,
                )
                stack.enter_context(
                    mock.patch.object(fr, "_load_state", return_value=state)
                )
                stack.enter_context(
                    mock.patch.object(
                        fr, "_focus_existing", return_value="videoavci@local"
                    )
                )
                cleanup = stack.enter_context(
                    mock.patch.object(fr, "_cleanup_stale_state")
                )
                popen = stack.enter_context(
                    mock.patch.object(fr.subprocess, "Popen")
                )
                save_state = stack.enter_context(
                    mock.patch.object(fr, "_save_state")
                )
                addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "videoavci@local")
        cleanup.assert_not_called()
        popen.assert_not_called()
        self.assertEqual(
            installs,
            [
                {"path": str(Path("/tmp") / ub_spec["filename"]), "temporary": True},
                {"path": str(Path("/tmp") / adguard_spec["filename"]), "temporary": True},
            ],
        )
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["blockers"], [ub_spec["id"], adguard_spec["id"]])
        self.assertEqual(saved["session_id"], "sid-9")

    def test_existing_session_with_partial_blockers_installs_only_missing(self):
        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-10",
            "addon": "videoavci@local",
            "blockers": [ub_spec["id"]],
        }
        installs: list[dict | None] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            if path.endswith("/moz/addon/install"):
                installs.append(payload)
                return {"value": adguard_spec["id"]}
            raise AssertionError((method, path, payload))

        adblock_xpis = [
            (ub_spec, Path("/tmp") / ub_spec["filename"]),
            (adguard_spec, Path("/tmp") / adguard_spec["filename"]),
        ]
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                self._patches(
                    stack,
                    root_path,
                    fake_http,
                    mock.Mock(),
                    adblock_xpis=adblock_xpis,
                )
                stack.enter_context(
                    mock.patch.object(fr, "_load_state", return_value=state)
                )
                stack.enter_context(
                    mock.patch.object(
                        fr, "_focus_existing", return_value="videoavci@local"
                    )
                )
                save_state = stack.enter_context(
                    mock.patch.object(fr, "_save_state")
                )
                addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "videoavci@local")
        self.assertEqual(
            installs,
            [{"path": str(Path("/tmp") / adguard_spec["filename"]), "temporary": True}],
        )
        saved = save_state.call_args.args[0]
        self.assertEqual(saved["blockers"], [ub_spec["id"], adguard_spec["id"]])

    def test_existing_session_with_all_blockers_only_focuses(self):
        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-11",
            "addon": "videoavci@local",
            "blockers": [ub_spec["id"], adguard_spec["id"]],
        }
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                self._patches(stack, root_path, mock.Mock(), mock.Mock())
                stack.enter_context(
                    mock.patch.object(fr, "_load_state", return_value=state)
                )
                stack.enter_context(
                    mock.patch.object(
                        fr, "_focus_existing", return_value="videoavci@local"
                    )
                )
                ensure = stack.enter_context(
                    mock.patch.object(
                        fr,
                        "ensure_adblock_xpis",
                        side_effect=AssertionError("yeniden indirilmemeli"),
                    )
                )
                save_state = stack.enter_context(
                    mock.patch.object(fr, "_save_state")
                )
                addon = fr.launch_firefox_ready(project_dir=root_path)

        self.assertEqual(addon, "videoavci@local")
        ensure.assert_not_called()
        save_state.assert_not_called()

    def test_launch_cleans_up_session_and_process_on_failure(self):
        class FakeProcess:
            pid = 424243

            def poll(self):
                return None

        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path == "/status":
                return {"value": {"ready": True}}
            if path == "/session":
                return {"value": {"sessionId": "sid-2"}}
            if path.endswith("/moz/addon/install"):
                raise RuntimeError("eklenti yüklenemedi")
            return {"value": None}

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                self._patches(stack, root_path, fake_http, FakeProcess())
                stop_process = stack.enter_context(mock.patch.object(fr, "_stop_process"))
                clear_state = stack.enter_context(mock.patch.object(fr, "_clear_state"))
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                with self.assertRaises(RuntimeError):
                    fr.launch_firefox_ready(project_dir=root_path)

        stop_process.assert_called_once_with(424243)
        clear_state.assert_called_once()
        save_state.assert_not_called()
        self.assertTrue(
            any(
                method == "DELETE" and path == "/session/sid-2"
                for method, path, _payload in calls
            )
        )


class FirefoxReadyPairingTests(unittest.TestCase):
    TOKEN = "A" * 32

    def test_pair_extension_token_uses_temporary_tab_and_restores_window(self):
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path.endswith("/moz/context"):
                return {"value": None}
            if path.endswith("/execute/sync"):
                return {"value": "11111111-2222-3333-4444-555555555555"}
            if method == "GET" and path.endswith("/window"):
                return {"value": "original-handle"}
            if path.endswith("/window/new"):
                return {"value": {"handle": "pair-handle", "type": "tab"}}
            if path.endswith("/execute/async"):
                return {"value": {"ok": True}}
            return {"value": None}

        with mock.patch.object(fr, "_http_json", side_effect=fake_http):
            paired = fr._pair_extension_token(
                4567, "sid-pair", "videoavci@local", self.TOKEN
            )

        self.assertTrue(paired)
        paths = [(method, path) for method, path, _payload in calls]
        self.assertIn(("POST", "/session/sid-pair/moz/context"), paths)
        # Eklenti sayfası ayrı sekmede açılır, kullanıcının sekmesi değişmez.
        self.assertEqual(
            [payload for method, path, payload in calls if path.endswith("/moz/context")],
            [{"context": "chrome"}, {"context": "content"}],
        )
        new_index = next(
            i for i, (method, path) in enumerate(paths)
            if method == "POST" and path.endswith("/window/new")
        )
        switch_new_index = next(
            i
            for i, (method, path, payload) in enumerate(calls)
            if method == "POST"
            and path.endswith("/window")
            and payload == {"handle": "pair-handle"}
        )
        self.assertGreater(switch_new_index, new_index)
        self.assertTrue(
            any(
                method == "POST"
                and path.endswith("/url")
                and payload
                == {
                    "url": "moz-extension://11111111-2222-3333-4444-555555555555/popup.html"
                }
                for method, path, payload in calls
            )
        )
        async_calls = [
            payload for method, path, payload in calls
            if method == "POST" and path.endswith("/execute/async")
        ]
        self.assertEqual(
            async_calls,
            [{"script": fr._PAIR_EXTENSION_SCRIPT, "args": [self.TOKEN]}],
        )
        delete_index = next(
            i for i, (method, path) in enumerate(paths)
            if method == "DELETE" and path.endswith("/window")
        )
        restore_index = next(
            i
            for i, (method, path, payload) in enumerate(calls)
            if method == "POST"
            and path.endswith("/window")
            and payload == {"handle": "original-handle"}
        )
        self.assertLess(delete_index, restore_index)

    def test_pair_extension_token_closes_tab_and_restores_on_failure(self):
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path.endswith("/moz/context"):
                return {"value": None}
            if path.endswith("/execute/sync"):
                return {"value": "11111111-2222-3333-4444-555555555555"}
            if method == "GET" and path.endswith("/window"):
                return {"value": "original-handle"}
            if path.endswith("/window/new"):
                return {"value": {"handle": "pair-handle", "type": "tab"}}
            if path.endswith("/execute/async"):
                raise RuntimeError("eşleştirme betiği başarısız")
            return {"value": None}

        with mock.patch.object(fr, "_http_json", side_effect=fake_http):
            with self.assertRaises(RuntimeError):
                fr._pair_extension_token(
                    4567, "sid-fail", "videoavci@local", self.TOKEN
                )

        self.assertTrue(
            any(
                method == "DELETE" and path == "/session/sid-fail/window"
                for method, path, _payload in calls
            )
        )
        self.assertTrue(
            any(
                method == "POST"
                and path == "/session/sid-fail/window"
                and payload == {"handle": "original-handle"}
                for method, path, payload in calls
            )
        )

    def test_pair_extension_token_does_not_close_tab_if_switch_fails(self):
        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path.endswith("/moz/context"):
                return {"value": None}
            if path.endswith("/execute/sync"):
                return {"value": "11111111-2222-3333-4444-555555555555"}
            if method == "GET" and path.endswith("/window"):
                return {"value": "original-handle"}
            if path.endswith("/window/new"):
                return {"value": {"handle": "pair-handle", "type": "tab"}}
            if method == "POST" and path.endswith("/window"):
                raise RuntimeError("sekme değiştirilemedi")
            return {"value": None}

        with mock.patch.object(fr, "_http_json", side_effect=fake_http):
            with self.assertRaises(RuntimeError):
                fr._pair_extension_token(
                    4567, "sid-switch", "videoavci@local", self.TOKEN
                )

        self.assertFalse(
            any(method == "DELETE" for method, _path, _payload in calls),
            "aktif sekme yanlışlıkla kapatılmamalı",
        )

    def test_pair_extension_token_safe_validates_and_redacts_logs(self):
        with mock.patch.object(fr, "_pair_extension_token") as pair:
            with self.assertLogs("videoavci.firefox_ready", level="WARNING") as logs:
                self.assertFalse(
                    fr._pair_extension_token_safe(4567, "sid", "addon@test", "")
                )
                self.assertFalse(
                    fr._pair_extension_token_safe(
                        4567, "sid", "addon@test", "kisa"
                    )
                )
            pair.assert_not_called()
        joined = "\n".join(logs.output)
        self.assertIn("otomatik eşleştirme atlandı", joined)
        self.assertNotIn("kisa", joined)

        with mock.patch.object(
            fr, "_pair_extension_token", side_effect=RuntimeError("bağlantı hatası")
        ):
            with self.assertLogs("videoavci.firefox_ready", level="WARNING") as logs:
                self.assertFalse(
                    fr._pair_extension_token_safe(
                        4567, "sid", "addon@test", self.TOKEN
                    )
                )
        self.assertNotIn(self.TOKEN, "\n".join(logs.output))

    def test_launch_pairs_extension_token_without_saving_it(self):
        class FakeProcess:
            pid = 424250

            def poll(self):
                return None

        calls: list[tuple[str, str, dict | None]] = []

        def fake_http(method, port, path, payload=None, timeout=30.0):
            calls.append((method, path, payload))
            if path == "/status":
                return {"value": {"ready": True}}
            if path == "/session":
                return {"value": {"sessionId": "sid-pairlaunch"}}
            if path.endswith("/moz/addon/install"):
                return {"value": "videoavci@local"}
            if path.endswith("/moz/context"):
                return {"value": None}
            if path.endswith("/execute/sync"):
                return {"value": "11111111-2222-3333-4444-555555555555"}
            if method == "GET" and path.endswith("/window"):
                return {"value": "original-handle"}
            if path.endswith("/window/new"):
                return {"value": {"handle": "pair-handle", "type": "tab"}}
            if path.endswith("/execute/async"):
                return {"value": {"ok": True}}
            return {"value": None}

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(fr, "READY_LOG", root_path / "firefox-ready.log"))
                stack.enter_context(mock.patch.object(fr, "READY_STATE", root_path / "firefox-ready.json"))
                stack.enter_context(mock.patch.object(fr, "GECKODRIVER_DIR", root_path / "bin"))
                stack.enter_context(mock.patch.object(fr, "_load_state", return_value={}))
                stack.enter_context(mock.patch.object(fr, "_focus_existing", return_value=""))
                stack.enter_context(mock.patch.object(fr, "find_firefox", return_value="/usr/bin/firefox"))
                stack.enter_context(mock.patch.object(fr, "ensure_geckodriver", return_value="/tmp/geckodriver"))
                stack.enter_context(mock.patch.object(fr, "build_xpi", return_value=root_path / "test.xpi"))
                stack.enter_context(mock.patch.object(fr, "ensure_adblock_xpis", return_value=[]))
                stack.enter_context(mock.patch.object(fr, "_free_port", return_value=4568))
                stack.enter_context(mock.patch.object(fr.subprocess, "Popen", return_value=FakeProcess()))
                stack.enter_context(mock.patch.object(fr, "_http_json", side_effect=fake_http))
                stack.enter_context(mock.patch.object(fr, "_state_dirs"))
                stack.enter_context(mock.patch.object(fr, "_rotate_log"))
                stack.enter_context(mock.patch.object(fr, "_watch_browser_process"))
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                addon = fr.launch_firefox_ready(
                    project_dir=root_path, api_token=self.TOKEN
                )

        self.assertEqual(addon, "videoavci@local")
        async_calls = [
            payload for method, path, payload in calls
            if method == "POST" and path.endswith("/execute/async")
        ]
        self.assertEqual(
            async_calls,
            [{"script": fr._PAIR_EXTENSION_SCRIPT, "args": [self.TOKEN]}],
        )
        saved = save_state.call_args.args[0]
        self.assertNotIn(self.TOKEN, json.dumps(saved))
        urls = [
            payload["url"] for method, path, payload in calls
            if method == "POST" and path.endswith("/url") and payload
        ]
        self.assertEqual(
            urls,
            [
                "moz-extension://11111111-2222-3333-4444-555555555555/popup.html",
                "about:newtab",
            ],
        )

    def test_existing_session_is_paired_before_returning(self):
        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-11",
            "addon": "videoavci@local",
            "blockers": [ub_spec["id"], adguard_spec["id"]],
        }
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(fr, "_load_state", return_value=state))
                stack.enter_context(mock.patch.object(fr, "_focus_existing", return_value="videoavci@local"))
                pair = stack.enter_context(
                    mock.patch.object(fr, "_pair_extension_token", return_value=True)
                )
                stack.enter_context(mock.patch.object(fr, "ensure_adblock_xpis"))
                stack.enter_context(mock.patch.object(fr, "ensure_geckodriver"))
                stack.enter_context(mock.patch.object(fr.subprocess, "Popen"))
                save_state = stack.enter_context(mock.patch.object(fr, "_save_state"))
                addon = fr.launch_firefox_ready(
                    project_dir=root_path, api_token=self.TOKEN
                )
        self.assertEqual(addon, "videoavci@local")
        pair.assert_called_once_with(
            4444, "sid-11", "videoavci@local", self.TOKEN
        )
        save_state.assert_not_called()

    def test_existing_session_pairing_failure_does_not_block_focus(self):
        ub_spec, adguard_spec = fr.ADBLOCK_EXTENSION_SPECS
        state = {
            "pid": os.getpid(),
            "port": 4444,
            "session_id": "sid-12",
            "addon": "videoavci@local",
            "blockers": [ub_spec["id"], adguard_spec["id"]],
        }
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(fr, "_load_state", return_value=state))
                stack.enter_context(mock.patch.object(fr, "_focus_existing", return_value="videoavci@local"))
                stack.enter_context(
                    mock.patch.object(
                        fr, "_pair_extension_token", side_effect=RuntimeError("geçici hata")
                    )
                )
                stack.enter_context(mock.patch.object(fr, "ensure_adblock_xpis"))
                stack.enter_context(mock.patch.object(fr, "ensure_geckodriver"))
                stack.enter_context(mock.patch.object(fr.subprocess, "Popen"))
                stack.enter_context(mock.patch.object(fr, "_save_state"))
                with self.assertLogs("videoavci.firefox_ready", level="WARNING") as logs:
                    addon = fr.launch_firefox_ready(
                        project_dir=root_path, api_token=self.TOKEN
                    )
        self.assertEqual(addon, "videoavci@local")
        self.assertNotIn(self.TOKEN, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
