"""Kurulum yardımcıları ve install.sh akışı testleri."""

from __future__ import annotations

import io
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import install_gui
from core import installer as installer_module
from core.config import PROJECT_DIR, VERSION
from core.installer import (
    data_home,
    desktop_dir,
    desktop_shortcut_path,
    detect_all,
    entry_points_to_project,
    install_script_args,
    launch_command,
    manual_install_command,
    update_command,
    menu_entry_path,
)


class InstallerPathTests(unittest.TestCase):
    def test_entry_points_to_project_true(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "videoavci.desktop"
            path.write_text(
                f'Exec="{PROJECT_DIR / "baslat.sh"}"\nIcon={PROJECT_DIR / "assets" / "icon.png"}\n',
                encoding="utf-8",
            )
            self.assertTrue(entry_points_to_project(path))

    def test_entry_points_to_project_false(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "videoavci.desktop"
            path.write_text('Exec="/usr/bin/other-app"\n', encoding="utf-8")
            self.assertFalse(entry_points_to_project(path))

    def test_entry_points_to_project_missing_file(self):
        self.assertFalse(entry_points_to_project(Path("/tmp/abrek-missing.desktop")))

    def test_data_home_respects_env(self):
        os.environ["XDG_DATA_HOME"] = "/tmp/opencode/abrek-data"
        try:
            self.assertEqual(data_home(), Path("/tmp/opencode/abrek-data"))
        finally:
            del os.environ["XDG_DATA_HOME"]

    def test_desktop_dir_respects_env(self):
        os.environ["XDG_DESKTOP_DIR"] = "/tmp/opencode/abrek-desktop"
        try:
            self.assertEqual(desktop_dir(), Path("/tmp/opencode/abrek-desktop"))
        finally:
            del os.environ["XDG_DESKTOP_DIR"]

    def test_path_helpers(self):
        os.environ["XDG_DATA_HOME"] = "/tmp/opencode/abrek-data"
        os.environ["XDG_DESKTOP_DIR"] = "/tmp/opencode/abrek-desktop"
        try:
            self.assertEqual(menu_entry_path(), Path("/tmp/opencode/abrek-data/applications/videoavci.desktop"))
            self.assertEqual(desktop_shortcut_path(), Path("/tmp/opencode/abrek-desktop/Abrek Download.desktop"))
        finally:
            del os.environ["XDG_DATA_HOME"]
            del os.environ["XDG_DESKTOP_DIR"]


class InstallerCommandTests(unittest.TestCase):
    def test_install_script_args(self):
        self.assertEqual(
            install_script_args(True, False, False),
            ["bash", str(PROJECT_DIR / "install.sh"), "--menu"],
        )
        self.assertEqual(
            install_script_args(False, True, True),
            ["bash", str(PROJECT_DIR / "install.sh"), "--desktop", "--prepare"],
        )
        self.assertEqual(
            install_script_args(True, True, True),
            ["bash", str(PROJECT_DIR / "install.sh"), "--menu", "--desktop", "--prepare"],
        )
        self.assertEqual(
            install_script_args(False, False, False, uninstall=True),
            ["bash", str(PROJECT_DIR / "install.sh"), "--uninstall"],
        )

    def test_launch_command(self):
        command = launch_command()
        self.assertEqual(command[0], "bash")
        self.assertTrue(command[1].endswith("baslat.sh"))

    def test_update_command_shape(self):
        command = update_command()
        self.assertEqual(command[:2], ["bash", "-lc"])
        joined = command[-1]
        self.assertIn("guncelle.sh", joined)
        # Proje bir git deposuysa pull adımı eklenir.
        if (PROJECT_DIR / ".git").exists():
            self.assertIn("pull", joined)
            self.assertIn("--ff-only", joined)

    def test_manual_install_command(self):
        self.assertIn("yt-dlp", manual_install_command(["yt-dlp"]))
        self.assertEqual(manual_install_command([]), "")

    def test_js_runtime_install_command_uses_safe_prepare_script(self):
        command = installer_module.js_runtime_install_command(PROJECT_DIR)
        self.assertEqual(
            command,
            ["bash", str(PROJECT_DIR / "install.sh"), "--prepare"],
        )
        self.assertFalse(any("curl" in part or "deno.land" in part for part in command))


class DependencyDownloadTests(unittest.TestCase):
    def test_wget_fallback_streams_through_byte_limit(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            fake_bin = temp / "bin"
            fake_bin.mkdir()
            marker = temp / "wget-wrote-unbounded-file"
            curl = fake_bin / "curl"
            curl.write_text("#!/bin/sh\nexit 22\n", encoding="utf-8")
            wget = fake_bin / "wget"
            wget.write_text(
                "#!/bin/sh\n"
                "output=\n"
                "while [ \"$#\" -gt 0 ]; do\n"
                "  if [ \"$1\" = \"-O\" ]; then shift; output=$1; break; fi\n"
                "  shift\n"
                "done\n"
                "if [ \"$output\" = \"-\" ]; then\n"
                "  exec \"$ABREK_TEST_PYTHON\" -c "
                "'import sys; sys.stdout.buffer.write(b\"x\" * 1048576)'\n"
                "fi\n"
                f"printf oversized > \"$output\"\nprintf written > {str(marker)!r}\n",
                encoding="utf-8",
            )
            curl.chmod(0o755)
            wget.chmod(0o755)
            destination = temp / "download.bin"
            env = {
                **os.environ,
                "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
                "ABREK_TEST_PYTHON": sys.executable,
            }
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    'source "$1"; abrek_download_file "$2" "$3" "$4" 10 32',
                    "bash",
                    str(root / "deps.sh"),
                    sys.executable,
                    "https://example.test/archive",
                    str(destination),
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())
            self.assertFalse(marker.exists())


class InstallerDetectionTests(unittest.TestCase):
    def test_detect_all_shape(self):
        data = detect_all()
        self.assertEqual(data["version"], VERSION)
        self.assertIn("checks", data)
        expected = {
            "python",
            "tkinter",
            "venv",
            "packages",
            "system_tools",
            "ffmpeg",
            "ffprobe",
            "js_runtime",
            "geckodriver",
            "menu_entry",
            "desktop_shortcut",
        }
        self.assertEqual(set(data["checks"]), expected)
        for check in data["checks"].values():
            self.assertIn(check["status"], {"ok", "warn", "missing", "off"})


class InstallerDependencyTests(unittest.TestCase):
    def test_package_names_arch_includes_python_ffmpeg_tk(self):
        with mock.patch("core.installer.package_manager", return_value="pacman"):
            packages = installer_module._package_names(
                missing_ffmpeg=True,
                missing_tk=True,
                missing_js=False,
                missing_venv=True,
            )
        self.assertEqual(packages, ["python", "ffmpeg", "tk"])

    def test_package_names_apt_includes_venv_and_tk(self):
        with mock.patch("core.installer.package_manager", return_value="apt-get"):
            packages = installer_module._package_names(
                missing_ffmpeg=True,
                missing_tk=True,
                missing_js=False,
                missing_python=True,
                missing_venv=True,
            )
        self.assertEqual(
            packages,
            ["python3", "python3-venv", "ffmpeg", "python3-tk"],
        )

    def test_package_names_fedora_includes_tkinter(self):
        with mock.patch("core.installer.package_manager", return_value="dnf"):
            packages = installer_module._package_names(
                missing_ffmpeg=True,
                missing_tk=True,
                missing_js=False,
                missing_venv=True,
            )
        self.assertEqual(packages, ["python3-pip", "ffmpeg", "python3-tkinter"])

    def test_package_names_system_tools_for_each_manager(self):
        tools = set(installer_module.SYSTEM_TOOL_ORDER)
        expected = {
            "pacman": [
                "curl",
                "ca-certificates",
                "xdg-utils",
                "xdg-user-dirs",
                "libnotify",
                "python-gobject",
            ],
            "apt-get": [
                "curl",
                "ca-certificates",
                "xdg-utils",
                "xdg-user-dirs",
                "libnotify-bin",
                "python3-gi",
            ],
            "dnf": [
                "curl",
                "ca-certificates",
                "xdg-utils",
                "xdg-user-dirs",
                "libnotify",
                "python3-gobject",
            ],
            "zypper": [
                "curl",
                "ca-certificates",
                "xdg-utils",
                "xdg-user-dirs",
                "libnotify-tools",
                "python3-gobject",
            ],
        }
        for manager, packages in expected.items():
            with self.subTest(manager=manager):
                with mock.patch("core.installer.package_manager", return_value=manager):
                    result = installer_module._package_names(
                        missing_ffmpeg=False,
                        missing_tk=False,
                        missing_js=False,
                        missing_tools=tools,
                    )
                self.assertEqual(result, packages)

    def test_required_python_modules_match_deps_script_and_requirements(self):
        deps_text = (PROJECT_DIR / "deps.sh").read_text(encoding="utf-8")
        match = re.search(r'^ABREK_PYTHON_MODULES="([^"]+)"', deps_text, re.MULTILINE)
        self.assertIsNotNone(match, "deps.sh içinde ABREK_PYTHON_MODULES bulunamadı")
        self.assertEqual(
            tuple(match.group(1).split()),
            installer_module.REQUIRED_PYTHON_MODULES,
        )
        requirements = (PROJECT_DIR / "requirements.txt").read_text(encoding="utf-8")
        for package in (
            "yt-dlp[default]",
            "requests[socks]",
            "imageio-ffmpeg",
            "pystray",
            "Pillow",
        ):
            self.assertIn(package, requirements)

    def test_system_tools_status_reports_missing_and_ok(self):
        with (
            mock.patch.object(installer_module.shutil, "which", return_value=None),
            mock.patch.object(
                installer_module, "_ca_certificates_available", return_value=False
            ),
            mock.patch.object(installer_module, "_gio_available", return_value=False),
        ):
            check, missing = installer_module._system_tools_status()
        self.assertEqual(check.key, "system_tools")
        self.assertEqual(check.status, "missing")
        self.assertEqual(missing, set(installer_module.SYSTEM_TOOL_ORDER))
        for label in installer_module.SYSTEM_TOOL_LABELS.values():
            self.assertIn(label, check.detail)

        with (
            mock.patch.object(
                installer_module.shutil, "which", return_value="/usr/bin/tool"
            ),
            mock.patch.object(
                installer_module, "_ca_certificates_available", return_value=True
            ),
            mock.patch.object(installer_module, "_gio_available", return_value=True),
        ):
            ok_check, missing_when_ok = installer_module._system_tools_status()
        self.assertEqual(ok_check.status, "ok")
        self.assertEqual(missing_when_ok, set())
        self.assertIn("curl", ok_check.detail)

    def test_ca_certificates_availability_respects_ssl_cert_file(self):
        with tempfile.TemporaryDirectory() as root:
            cert = Path(root) / "ca.pem"
            cert.write_text("cert", encoding="utf-8")
            with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
                self.assertTrue(installer_module._ca_certificates_available())
            with mock.patch.dict(
                os.environ, {"SSL_CERT_FILE": str(Path(root) / "missing.pem")}
            ):
                # Test makinesinde sistem CA dosyası varsa yine bulunabilir;
                # en azından geçersiz SSL_CERT_FILE hata vermemeli.
                self.assertIsInstance(installer_module._ca_certificates_available(), bool)

    def test_detect_all_reports_missing_system_tools(self):
        check = installer_module.Check("system_tools", "missing", "Eksik: curl")
        with (
            mock.patch("core.installer.package_manager", return_value="pacman"),
            mock.patch.object(
                installer_module, "_system_tools_status", return_value=(check, {"curl"})
            ),
            mock.patch("core.installer.is_app_running", return_value=False),
        ):
            data = detect_all()
        self.assertEqual(data["checks"]["system_tools"]["status"], "missing")
        self.assertIn("curl", data["missing_system_packages"])
        self.assertFalse(data["dependencies_ready"])

    def test_venv_check_verifies_imageio_ffmpeg(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root)
            venv_python = project / ".venv" / "bin" / "python"
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("", encoding="utf-8")
            payload = {
                "python": "3.14.0",
                "yt_dlp": "2026.12.12",
                "requests": "2.34.2",
                "imageio_ffmpeg": "0.8.2",
            }
            result = subprocess.CompletedProcess(
                [], 0, json.dumps(payload), ""
            )
            with mock.patch("core.installer._run", return_value=result) as run:
                venv_check, packages_check = installer_module._venv_details(project)
        code = run.call_args[0][0][2]
        self.assertIn("find_spec", code)
        for module in installer_module.REQUIRED_PYTHON_MODULES:
            self.assertIn(module, code)
        self.assertIn("imageio_ffmpeg", code)
        self.assertIn("PIL", code)
        self.assertIn("pystray", code)
        self.assertEqual(venv_check.status, "ok")
        self.assertEqual(packages_check.status, "ok")
        self.assertIn("imageio-ffmpeg 0.8.2", packages_check.detail)

    def test_detect_all_offers_system_ffmpeg_when_only_bundled_exists(self):
        real_which = shutil.which

        def fake_which(name):
            if name in {"ffmpeg", "ffprobe"}:
                return None
            return real_which(name)

        with (
            mock.patch("core.installer.package_manager", return_value="pacman"),
            mock.patch("core.installer.shutil.which", side_effect=fake_which),
            mock.patch(
                "core.installer.find_ffmpeg",
                return_value="/opt/bundled/ffmpeg-linux",
            ),
            mock.patch("core.installer.find_ffprobe", return_value=""),
            mock.patch(
                "core.installer._binary_version",
                side_effect=lambda path, args=("--version",): (
                    "ffmpeg version 9.0.2" if path == "/opt/bundled/ffmpeg-linux" else ""
                ),
            ),
            mock.patch("core.installer.is_app_running", return_value=False),
        ):
            data = detect_all()

        self.assertIn("ffmpeg", data["missing_system_packages"])
        self.assertEqual(data["checks"]["ffmpeg"]["status"], "warn")
        self.assertIn("gömülü", data["checks"]["ffmpeg"]["detail"])
        self.assertEqual(data["checks"]["ffprobe"]["status"], "warn")
        self.assertFalse(data["dependencies_ready"])

    def test_system_tkinter_check_ignores_local_fallback_env(self):
        result = subprocess.CompletedProcess([], 0, "8.6\n", "")
        with mock.patch.object(installer_module, "_run", return_value=result) as run:
            ok, detail = installer_module._system_tkinter_detail()
        self.assertTrue(ok)
        self.assertEqual(detail, "Tk 8.6")
        env = run.call_args.kwargs["env"]
        self.assertNotIn("LD_LIBRARY_PATH", env)
        self.assertNotIn("TK_LIBRARY", env)

    def test_system_tkinter_check_reports_failure(self):
        result = subprocess.CompletedProcess([], 1, "", "ImportError")
        with mock.patch.object(installer_module, "_run", return_value=result):
            ok, detail = installer_module._system_tkinter_detail()
        self.assertFalse(ok)
        self.assertEqual(detail, "")

    def test_detect_all_reports_local_tk_fallback_as_missing_system_package(self):
        fake_tk = types.ModuleType("tkinter")
        fake_tk.TkVersion = 8.6
        with (
            mock.patch.object(
                installer_module, "_system_tkinter_detail", return_value=(False, "")
            ),
            mock.patch.dict(sys.modules, {"tkinter": fake_tk}),
            mock.patch("core.installer.package_manager", return_value="pacman"),
            mock.patch("core.installer.is_app_running", return_value=False),
        ):
            data = detect_all()
        self.assertIn("tk", data["missing_system_packages"])
        self.assertEqual(data["checks"]["tkinter"]["status"], "warn")
        self.assertIn("yerel yedek", data["checks"]["tkinter"]["detail"])
        self.assertFalse(data["dependencies_ready"])

    def test_install_script_help_mentions_all_dependencies(self):
        result = subprocess.run(
            ["bash", str(PROJECT_DIR / "install.sh"), "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("--prepare", result.stdout)
        self.assertIn("ffmpeg", result.stdout)
        self.assertIn("Tkinter", result.stdout)
        self.assertIn("geckodriver", result.stdout)
        self.assertIn("curl", result.stdout)
        self.assertIn("xdg-utils", result.stdout)
        self.assertIn("libnotify", result.stdout)
        self.assertIn("PyGObject", result.stdout)
        self.assertIn("--bootstrap", result.stdout)

    def test_detect_all_rejects_python_older_than_311(self):
        with (
            mock.patch.object(installer_module.sys, "version_info", (3, 10, 12)),
            mock.patch("core.installer.package_manager", return_value="pacman"),
            mock.patch("core.installer.is_app_running", return_value=False),
        ):
            data = detect_all()
        self.assertEqual(data["checks"]["python"]["status"], "missing")
        self.assertIn("python", data["missing_system_packages"])
        self.assertFalse(data["dependencies_ready"])

        with (
            mock.patch.object(installer_module.sys, "version_info", (3, 11, 0)),
            mock.patch("core.installer.package_manager", return_value="pacman"),
            mock.patch("core.installer.is_app_running", return_value=False),
        ):
            accepted = detect_all()
        self.assertEqual(accepted["checks"]["python"]["status"], "ok")

    def test_install_gui_without_display_reports_localized_error(self):
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env["ABREK_LANG"] = "en"
        result = subprocess.run(
            [sys.executable, str(PROJECT_DIR / "install_gui.py")],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("No graphical session found", result.stderr)

    def test_install_gui_cli_modes_do_not_require_gui_import(self):
        version = subprocess.run(
            [sys.executable, str(PROJECT_DIR / "install_gui.py"), "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertEqual(version.stdout.strip(), VERSION)

        help_result = subprocess.run(
            [sys.executable, str(PROJECT_DIR / "install_gui.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--detect", help_result.stdout)

    def test_install_gui_launcher_detect_is_read_only_cli(self):
        env = dict(os.environ)
        env["PYTHON"] = sys.executable
        env["ABREK_SKIP_JS_INSTALL"] = "1"
        env["ABREK_SKIP_GECKODRIVER_INSTALL"] = "1"
        result = subprocess.run(
            ["bash", str(PROJECT_DIR / "install-gui.sh"), "--detect"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["version"], VERSION)
        self.assertIn("system_tools", data["checks"])


class InstallScriptTests(unittest.TestCase):
    def _fake_prepare_project(self, root: Path, install_succeeds: bool = True):
        bin_dir = root / "bin"
        bin_dir.mkdir()
        project = root / "project"
        (project / ".venv" / "bin").mkdir(parents=True)
        for filename in ("install.sh", "deps.sh", "requirements.txt", "requirements.lock"):
            shutil.copy2(PROJECT_DIR / filename, project / filename)

        cert = root / "ca-certificates.crt"
        cert.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")

        marker = root / "tk-installed"
        log = root / "pkexec.log"
        tk_root = root / "tk-root"
        (tk_root / "usr" / "lib" / "tk8.6").mkdir(parents=True)
        (tk_root / "usr" / "lib" / "libtk8.6.so").write_bytes(b"fake")

        def script(path: Path, content: str) -> None:
            path.write_text("#!/bin/bash\n" + content, encoding="utf-8")
            path.chmod(0o755)

        tk_check = (
            'if [ "$1" = "-c" ] && [ "$2" = "import tkinter" ]; then\n'
            '    [ -f "$FAKE_TK_INSTALLED" ] && exit 0\n'
            '    [ -n "${LD_LIBRARY_PATH:-}" ] && exit 0\n'
            "    exit 1\n"
            "fi\n"
            "exit 0\n"
        )
        script(bin_dir / "python3", tk_check)
        script(project / ".venv" / "bin" / "python", tk_check)
        # Sistem araçları testte deterministik olarak mevcut sayılır; böylece
        # gerçek makinedeki kurulum durumu test sonucunu değiştirmez.
        for tool in ("curl", "ffmpeg", "ffprobe", "xdg-open", "xdg-user-dir", "notify-send"):
            script(bin_dir / tool, "exit 0\n")
        script(
            bin_dir / "pacman",
            'printf \'pacman %s\\n\' "$*" >> "$FAKE_PKEXEC_LOG"\n' "exit 0\n",
        )
        script(bin_dir / "sudo", "exit 1\n")
        script(bin_dir / "id", "printf '%s\\n' 1000\n")
        exit_code = 0 if install_succeeds else 1
        script(
            bin_dir / "pkexec",
            'printf \'%s\\n\' "$*" >> "$FAKE_PKEXEC_LOG"\n'
            f"if [ {exit_code} -eq 0 ]; then\n"
            '    touch "$FAKE_TK_INSTALLED"\n'
            '    "$@"\n'
            "    exit $?\n"
            "fi\n"
            f"exit {exit_code}\n",
        )

        env = dict(os.environ)
        for key in ("PYTHON", "LD_LIBRARY_PATH", "TK_LIBRARY"):
            env.pop(key, None)
        env.update(
            {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "SSL_CERT_FILE": str(cert),
                "ABREK_TK_ROOT": str(tk_root),
                "ABREK_PACMAN_LOCK": str(root / "pacman.lck"),
                "FAKE_TK_INSTALLED": str(marker),
                "FAKE_PKEXEC_LOG": str(log),
                "ABREK_SKIP_JS_INSTALL": "1",
                "ABREK_SKIP_GECKODRIVER_INSTALL": "1",
                "DISPLAY": os.environ.get("DISPLAY", ":0"),
            }
        )
        return project, env, log

    def _fake_missing_tools_project(self, root: Path):
        """Tüm yardımcı sistem araçları eksikmiş gibi sınırlı PATH üretir."""
        bin_dir = root / "bin"
        bin_dir.mkdir()
        home = root / "home"
        home.mkdir()
        project = root / "project"
        (project / ".venv" / "bin").mkdir(parents=True)
        for filename in ("install.sh", "deps.sh", "requirements.txt", "requirements.lock"):
            shutil.copy2(PROJECT_DIR / filename, project / filename)

        cert = root / "ca-certificates.crt"
        cert.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        marker = root / "tk-installed"
        gio_marker = root / "gio-installed"
        log = root / "pkexec.log"

        def script(path: Path, content: str) -> None:
            path.write_text("#!/bin/bash\n" + content, encoding="utf-8")
            path.chmod(0o755)

        python_stub = (
            'if [ "$1" = "-c" ]; then\n'
            '    case "$2" in\n'
            '        "import tkinter")\n'
            '            [ -f "$FAKE_TK_INSTALLED" ] && exit 0\n'
            '            [ -n "${LD_LIBRARY_PATH:-}" ] && exit 0\n'
            "            exit 1 ;;\n"
            '        *"gi.require_version"*)\n'
            '            [ -f "$FAKE_GIO_INSTALLED" ] && exit 0\n'
            "            exit 1 ;;\n"
            "    esac\n"
            "fi\n"
            "exit 0\n"
        )
        script(bin_dir / "python3", python_stub)
        script(project / ".venv" / "bin" / "python", python_stub)
        script(
            bin_dir / "pacman",
            'printf \'pacman %s\\n\' "$*" >> "$FAKE_PKEXEC_LOG"\n' "exit 0\n",
        )
        script(bin_dir / "sudo", "exit 1\n")
        script(bin_dir / "id", "printf '%s\\n' 1000\n")
        script(
            bin_dir / "pkexec",
            'printf \'%s\\n\' "$*" >> "$FAKE_PKEXEC_LOG"\n'
            ': > "$FAKE_TK_INSTALLED"\n'
            ': > "$FAKE_GIO_INSTALLED"\n'
            '"$@"\n',
        )
        for name in ("dirname", "env"):
            target = shutil.which(name)
            self.assertIsNotNone(target, f"{name} bulunamadı")
            (bin_dir / name).symlink_to(target)

        env = dict(os.environ)
        for key in ("PYTHON", "LD_LIBRARY_PATH", "TK_LIBRARY", "ABREK_TK_ROOT"):
            env.pop(key, None)
        env.update(
            {
                "PATH": str(bin_dir),
                "HOME": str(home),
                "SSL_CERT_FILE": str(cert),
                "ABREK_PACMAN_LOCK": str(root / "pacman.lck"),
                "FAKE_TK_INSTALLED": str(marker),
                "FAKE_GIO_INSTALLED": str(gio_marker),
                "FAKE_PKEXEC_LOG": str(log),
                "ABREK_SKIP_JS_INSTALL": "1",
                "ABREK_SKIP_GECKODRIVER_INSTALL": "1",
                "DISPLAY": os.environ.get("DISPLAY", ":0"),
            }
        )
        return project, env, log

    def test_prepare_installs_missing_tk_even_with_local_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            project, env, log = self._fake_prepare_project(Path(root), True)
            result = subprocess.run(
                ["bash", str(project / "install.sh"), "--prepare"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("pacman -S --needed --noconfirm tk", log.read_text())
            self.assertIn("Sistem paketleri kuruldu.", output)
            self.assertIn("Tüm bağımlılıklar hazır.", output)

    def test_prepare_fails_when_tk_package_install_is_denied(self):
        with tempfile.TemporaryDirectory() as root:
            project, env, log = self._fake_prepare_project(Path(root), False)
            result = subprocess.run(
                ["bash", str(project / "install.sh"), "--prepare"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            self.assertIn("pacman -S --needed --noconfirm tk", log.read_text())
            self.assertIn("Sistem paketleri kurulamadı", output)
            self.assertIn("sudo pacman -S --needed tk", output)
            self.assertNotIn("Tüm bağımlılıklar hazır.", output)

    def test_prepare_clears_stale_pacman_lock_before_installing(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            project, env, log = self._fake_prepare_project(root_path, True)
            lock = root_path / "stale-db.lck"
            lock.write_text("stale", encoding="utf-8")
            env["ABREK_PACMAN_LOCK"] = str(lock)
            result = subprocess.run(
                ["bash", str(project / "install.sh"), "--prepare"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertFalse(lock.exists())
            self.assertIn("Eski pacman kilit dosyası temizleniyor", output)
            self.assertIn("pacman -S --needed --noconfirm tk", log.read_text())
            self.assertIn("Tüm bağımlılıklar hazır.", output)

    def test_prepare_detects_and_installs_missing_system_tools(self):
        with tempfile.TemporaryDirectory() as root:
            project, env, log = self._fake_missing_tools_project(Path(root))
            result = subprocess.run(
                [shutil.which("bash") or "bash", str(project / "install.sh"), "--prepare"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn(
                "pacman -S --needed --noconfirm "
                "ffmpeg curl xdg-utils xdg-user-dirs libnotify python-gobject tk",
                log.read_text(),
            )
            self.assertIn("Sistem paketleri kuruldu.", output)
            self.assertIn("Tüm bağımlılıklar hazır.", output)

    def test_bootstrap_prepares_runtime_without_full_prepare(self):
        with tempfile.TemporaryDirectory() as root:
            project, env, log = self._fake_prepare_project(Path(root), True)
            result = subprocess.run(
                ["bash", str(project / "install.sh"), "--bootstrap"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("pacman -S --needed --noconfirm tk", log.read_text())
            self.assertIn("Kurulum arayüzü ön hazırlığı tamamlandı.", output)
            self.assertNotIn("Tüm bağımlılıklar hazır.", output)

    def test_install_gui_without_display_falls_back_to_terminal_as_user(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            project = root_path / "project"
            project.mkdir()
            shutil.copy2(PROJECT_DIR / "install-gui.sh", project / "install-gui.sh")
            shutil.copy2(PROJECT_DIR / "deps.sh", project / "deps.sh")
            install_log = root_path / "install.log"
            sudo_log = root_path / "sudo.log"
            script = project / "install.sh"
            script.write_text(
                "#!/bin/bash\n"
                'printf \'%s\\n\' "$*" >> "$FAKE_INSTALL_LOG"\n'
                "exit 0\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            bin_dir = root_path / "bin"
            bin_dir.mkdir()
            sudo_stub = bin_dir / "sudo"
            sudo_stub.write_text(
                "#!/bin/bash\n"
                'printf \'%s\\n\' "$*" >> "$FAKE_SUDO_LOG"\n'
                "exit 1\n",
                encoding="utf-8",
            )
            sudo_stub.chmod(0o755)

            env = dict(os.environ)
            for key in (
                "DISPLAY",
                "WAYLAND_DISPLAY",
                "PYTHON",
                "LD_LIBRARY_PATH",
                "TK_LIBRARY",
            ):
                env.pop(key, None)
            env.update(
                {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                    "HOME": str(root_path / "home"),
                    "FAKE_INSTALL_LOG": str(install_log),
                    "FAKE_SUDO_LOG": str(sudo_log),
                }
            )
            result = subprocess.run(
                ["bash", str(project / "install-gui.sh")],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("Terminal kurulumuna geçiliyor", output)
            self.assertEqual(install_log.read_text(encoding="utf-8").strip(), "--all --prepare")
            self.assertFalse(sudo_log.exists())

    def test_install_gui_bootstraps_missing_tk_before_launching_gui(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            project = root_path / "project"
            (project / ".venv" / "bin").mkdir(parents=True)
            for filename in ("install-gui.sh", "deps.sh", "requirements.txt", "requirements.lock"):
                shutil.copy2(PROJECT_DIR / filename, project / filename)
            bin_dir = root_path / "bin"
            bin_dir.mkdir()
            home = root_path / "home"
            home.mkdir()
            install_log = root_path / "install.log"
            python_log = root_path / "python.log"
            tk_marker = root_path / "tk-ready"

            install_stub = project / "install.sh"
            install_stub.write_text(
                "#!/bin/bash\n"
                'printf \'%s\\n\' "$*" >> "$FAKE_INSTALL_LOG"\n'
                ': > "$FAKE_TK_READY"\n'
                "exit 0\n",
                encoding="utf-8",
            )
            install_stub.chmod(0o755)
            python_stub_content = (
                "#!/bin/bash\n"
                'if [ "$1" = "-c" ]; then\n'
                '    case "$2" in\n'
                '        "import tkinter")\n'
                '            [ -f "$FAKE_TK_READY" ] && exit 0\n'
                "            exit 1 ;;\n"
                '        "import sys")\n'
                "            exit 0 ;;\n"
                "    esac\n"
                "    exit 0\n"
                "fi\n"
                'if [ "$1" = "-" ]; then\n'
                "    exit 0\n"
                "fi\n"
                'printf \'%s\\n\' "$*" >> "$FAKE_PYTHON_LOG"\n'
                "exit 0\n"
            )
            for path in (
                bin_dir / "python3",
                project / ".venv" / "bin" / "python",
            ):
                path.write_text(python_stub_content, encoding="utf-8")
                path.chmod(0o755)
            dirname = shutil.which("dirname")
            self.assertIsNotNone(dirname)
            (bin_dir / "dirname").symlink_to(dirname)

            env = dict(os.environ)
            for key in (
                "PYTHON",
                "LD_LIBRARY_PATH",
                "TK_LIBRARY",
                "ABREK_TK_ROOT",
                "WAYLAND_DISPLAY",
            ):
                env.pop(key, None)
            env.update(
                {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                    "HOME": str(home),
                    "DISPLAY": ":0",
                    "FAKE_INSTALL_LOG": str(install_log),
                    "FAKE_PYTHON_LOG": str(python_log),
                    "FAKE_TK_READY": str(tk_marker),
                }
            )
            result = subprocess.run(
                [shutil.which("bash") or "bash", str(project / "install-gui.sh")],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("Python 3 / Tkinter eksik", output)
            self.assertTrue(tk_marker.exists())
            self.assertEqual(
                install_log.read_text(encoding="utf-8").strip(),
                "--bootstrap",
            )
            self.assertIn(
                str(project / "install_gui.py"),
                python_log.read_text(encoding="utf-8"),
            )

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            data_home = Path(root) / "data"
            desktop = Path(root) / "desktop"
            env = {
                **os.environ,
                "XDG_DATA_HOME": str(data_home),
                "XDG_DESKTOP_DIR": str(desktop),
            }
            subprocess.run(
                ["bash", str(PROJECT_DIR / "install.sh"), "--all"],
                check=True,
                env=env,
                cwd=PROJECT_DIR,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            menu = data_home / "applications" / "videoavci.desktop"
            shortcut = desktop / "Abrek Download.desktop"
            self.assertTrue(menu.is_file())
            self.assertTrue(shortcut.is_file())
            self.assertTrue(entry_points_to_project(menu))
            self.assertTrue(entry_points_to_project(shortcut))

            subprocess.run(
                ["bash", str(PROJECT_DIR / "install.sh"), "--uninstall"],
                check=True,
                env=env,
                cwd=PROJECT_DIR,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.assertFalse(menu.exists())
            self.assertFalse(shortcut.exists())


class InstallerProcessGroupTests(unittest.TestCase):
    def _app(self):
        app = install_gui.InstallerApp.__new__(install_gui.InstallerApp)
        app._queue = queue.Queue()
        app._proc = None
        app._busy = False
        app.root = mock.Mock()
        return app

    def test_run_worker_starts_new_session_and_reports_output(self):
        app = self._app()
        fake = mock.Mock()
        fake.pid = 4321
        fake.stdout = io.StringIO("kurulum satırı\n")
        fake.wait.return_value = 0
        with mock.patch.object(
            install_gui.subprocess, "Popen", return_value=fake
        ) as popen:
            app._run_worker(["echo", "x"])
        self.assertTrue(popen.call_args.kwargs.get("start_new_session"))
        self.assertEqual(app._queue.get_nowait(), ("log", "kurulum satırı"))
        self.assertEqual(app._queue.get_nowait(), ("finished", 0))

    def test_terminate_worker_escalates_to_sigkill_for_process_group(self):
        app = self._app()
        fake = mock.Mock()
        fake.pid = 4242
        fake.poll.return_value = None
        fake.wait.side_effect = [
            subprocess.TimeoutExpired(cmd=["x"], timeout=0.01),
            0,
        ]
        app._proc = fake
        with mock.patch.object(install_gui.os, "killpg") as killpg:
            app._terminate_worker(timeout=0.01)
        self.assertEqual(
            killpg.call_args_list,
            [
                mock.call(4242, signal.SIGTERM),
                mock.call(4242, signal.SIGKILL),
            ],
        )

    def test_on_close_requires_confirmation_when_busy_and_stops_worker(self):
        app = self._app()
        app._busy = True
        fake = mock.Mock()
        fake.pid = 4242
        fake.poll.return_value = None
        fake.wait.return_value = 0
        app._proc = fake
        with (
            mock.patch.object(
                install_gui,
                "messagebox",
                SimpleNamespace(askyesno=lambda *_args: False),
                create=True,
            ),
            mock.patch.object(install_gui.os, "killpg") as killpg,
        ):
            app._on_close()
        killpg.assert_not_called()
        app.root.destroy.assert_not_called()

        with (
            mock.patch.object(
                install_gui,
                "messagebox",
                SimpleNamespace(askyesno=lambda *_args: True),
                create=True,
            ),
            mock.patch.object(install_gui.os, "killpg") as killpg,
        ):
            app._on_close()
        killpg.assert_called_once_with(4242, signal.SIGTERM)
        app.root.destroy.assert_called_once_with()

    def test_process_group_termination_stops_grandchild(self):
        if os.name != "posix" or not Path("/proc").is_dir():
            self.skipTest("süreç grubu testi POSIX /proc gerektirir")
        app = self._app()
        script = (
            "import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "print(p.pid, flush=True)\n"
            "time.sleep(30)\n"
        )
        worker = threading.Thread(
            target=app._run_worker,
            args=([sys.executable, "-c", script],),
            daemon=True,
        )
        worker.start()
        child_pid = 0
        deadline = time.time() + 8
        while time.time() < deadline and not child_pid:
            try:
                kind, payload = app._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "log":
                try:
                    child_pid = int(str(payload).strip())
                except ValueError:
                    child_pid = 0
            elif kind == "finished":
                self.fail(f"Alt süreç beklenmedik şekilde bitti: {payload}")
        self.assertGreater(child_pid, 0, "torun süreç kimliği alınamadı")
        self.assertIsNotNone(app._proc)
        app._terminate_worker(timeout=2.0)
        worker.join(timeout=3.0)
        self.assertFalse(worker.is_alive())
        still_alive = True
        for _ in range(40):
            try:
                fields = Path(f"/proc/{child_pid}/stat").read_text(
                    encoding="utf-8", errors="replace"
                ).rsplit(")", 1)[1].split()
                still_alive = bool(fields and fields[0] != "Z")
            except (OSError, IndexError):
                still_alive = False
            if not still_alive:
                break
            time.sleep(0.05)
        self.assertFalse(still_alive, "torun süreç süreç grubuyla sonlandırılmadı")


class DepsScriptTests(unittest.TestCase):
    def _run_download(self, args, *, path: Path, env_extra=None):
        bash = shutil.which("bash") or "bash"
        env = dict(os.environ)
        env.pop("PYTHON", None)
        env["PATH"] = str(path)
        if env_extra:
            env.update(env_extra)
        script = 'source "$1"; shift; abrek_download_file "$@"'
        return subprocess.run(
            [bash, "-c", script, "bash", str(PROJECT_DIR / "deps.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_download_file_prefers_curl(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            bin_dir = root_path / "bin"
            bin_dir.mkdir()
            dest = root_path / "out.bin"
            log = root_path / "calls.log"
            for name, content in (("curl", "curl-ok"), ("wget", "wget-ok")):
                tool = bin_dir / name
                tool.write_text(
                    "#!/bin/bash\n"
                    'printf \'%s\\n\' "' + name + '" >> "$FAKE_LOG"\n'
                    f'printf \'{content}\' > "$FAKE_DEST"\n',
                    encoding="utf-8",
                )
                tool.chmod(0o755)
            result = self._run_download(
                [sys.executable, "https://example.invalid/file", str(dest), "10"],
                path=bin_dir,
                env_extra={"FAKE_LOG": str(log), "FAKE_DEST": str(dest)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dest.read_text(encoding="utf-8"), "curl-ok")
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["curl"])

    def test_download_file_falls_back_to_wget_when_curl_fails(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            bin_dir = root_path / "bin"
            bin_dir.mkdir()
            dest = root_path / "out.bin"
            log = root_path / "calls.log"
            curl = bin_dir / "curl"
            curl.write_text(
                "#!/bin/bash\n"
                'printf \'curl\\n\' >> "$FAKE_LOG"\n'
                "exit 7\n",
                encoding="utf-8",
            )
            curl.chmod(0o755)
            wget = bin_dir / "wget"
            wget.write_text(
                "#!/bin/bash\n"
                'printf \'wget\\n\' >> "$FAKE_LOG"\n'
                'printf \'wget-ok\' > "$FAKE_DEST"\n',
                encoding="utf-8",
            )
            wget.chmod(0o755)
            result = self._run_download(
                [sys.executable, "https://example.invalid/file", str(dest), "10"],
                path=bin_dir,
                env_extra={"FAKE_LOG": str(log), "FAKE_DEST": str(dest)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dest.read_text(encoding="utf-8"), "wget-ok")
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["curl", "wget"])

    def test_download_file_falls_back_to_python_without_curl_or_wget(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            empty_bin = root_path / "bin"
            empty_bin.mkdir()
            source = root_path / "source.txt"
            source.write_text("python-yedek-üç\n", encoding="utf-8")
            dest = root_path / "out.txt"
            result = self._run_download(
                [sys.executable, source.as_uri(), str(dest), "10"],
                path=empty_bin,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dest.read_text(encoding="utf-8"), "python-yedek-üç\n")

    def test_install_python_requirements_uses_locked_wheels_with_pip_options(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            requirements = root_path / "requirements.txt"
            requirements.write_text("yt-dlp[default]==2026.12.12\n", encoding="utf-8")
            lock = root_path / "requirements.lock"
            lock.write_text(
                "yt-dlp[default]==2026.12.12 \\\n"
                "    --hash=sha256:" + "0" * 64 + "\n",
                encoding="utf-8",
            )
            log = root_path / "pip.log"
            python = root_path / "python"
            python.write_text(
                "#!/bin/bash\n"
                'printf \'%s\\n\' "$*" >> "$FAKE_PIP_LOG"\n'
                "exit 0\n",
                encoding="utf-8",
            )
            python.chmod(0o755)
            bash = shutil.which("bash") or "bash"
            script = (
                'source "$1"; shift; '
                "abrek_install_python_requirements \"$@\""
            )
            env = dict(os.environ)
            env["FAKE_PIP_LOG"] = str(log)

            result = subprocess.run(
                [
                    bash,
                    "-c",
                    script,
                    "bash",
                    str(PROJECT_DIR / "deps.sh"),
                    str(python),
                    str(requirements),
                    "--upgrade",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            safe_flags = (
                "-m pip --isolated install --no-input "
                "--disable-pip-version-check --no-deps "
                "--only-binary=:all: --require-hashes"
            )
            self.assertEqual(
                log.read_text(encoding="utf-8").splitlines(),
                [
                    "-m pip --version",
                    "-m pip --version",
                    f"{safe_flags} --upgrade -r {lock}",
                ],
            )

            log.unlink()
            result = subprocess.run(
                [
                    bash,
                    "-c",
                    script,
                    "bash",
                    str(PROJECT_DIR / "deps.sh"),
                    str(python),
                    str(requirements),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                log.read_text(encoding="utf-8").splitlines(),
                [
                    "-m pip --version",
                    "-m pip --version",
                    f"{safe_flags} -r {lock}",
                ],
            )

    def test_install_python_requirements_rejects_missing_or_symlinked_lock(self):
        for case in ("missing", "symlink"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                root_path = Path(root)
                requirements = root_path / "requirements.txt"
                requirements.write_text("yt-dlp[default]==2026.12.12\n", encoding="utf-8")
                lock = root_path / "requirements.lock"
                if case == "symlink":
                    target = root_path / "real.lock"
                    target.write_text("yt-dlp[default]==2026.12.12\n", encoding="utf-8")
                    lock.symlink_to(target)
                log = root_path / "pip.log"
                python = root_path / "python"
                python.write_text(
                    "#!/bin/bash\n"
                    'printf \'%s\\n\' "$*" >> "$FAKE_PIP_LOG"\n'
                    "exit 0\n",
                    encoding="utf-8",
                )
                python.chmod(0o755)
                bash = shutil.which("bash") or "bash"
                script = (
                    'source "$1"; shift; '
                    "abrek_install_python_requirements \"$@\""
                )
                env = dict(os.environ)
                env["FAKE_PIP_LOG"] = str(log)
                result = subprocess.run(
                    [
                        bash,
                        "-c",
                        script,
                        "bash",
                        str(PROJECT_DIR / "deps.sh"),
                        str(python),
                        str(requirements),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Bağımlılık kilidi", result.stderr)
                self.assertFalse(log.exists())

    def test_requirements_lock_pins_direct_and_transitive_packages_with_hashes(self):
        requirements_text = (PROJECT_DIR / "requirements.txt").read_text(encoding="utf-8")
        lock_text = (PROJECT_DIR / "requirements.lock").read_text(encoding="utf-8")

        direct = {}
        for raw in requirements_text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?==([^\s;]+)", line)
            self.assertIsNotNone(match, f"requirements.txt satırı sabit değil: {line}")
            direct[match.group(1).lower()] = match.group(2)
        self.assertEqual(
            set(direct),
            {"yt-dlp", "requests", "imageio-ffmpeg", "pystray", "pillow"},
        )

        logical = []
        buffer = ""
        for raw in lock_text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("\\"):
                buffer += line[:-1].strip() + " "
                continue
            logical.append((buffer + line).strip())
            buffer = ""
        self.assertEqual(buffer, "")

        locked = {}
        for entry in logical:
            parts = re.split(r"\s+--hash=", entry)
            head, digests = parts[0].strip(), parts[1:]
            self.assertTrue(digests, f"kilit girdisinde hash yok: {head}")
            for digest in digests:
                self.assertRegex(digest.strip(), r"^sha256:[0-9a-f]{64}$")
            match = re.fullmatch(
                r"([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?==([^\s;]+)(?:\s*;.*)?",
                head,
            )
            self.assertIsNotNone(match, f"kilit başlığı geçersiz: {head[:80]}")
            name, version = match.group(1).lower(), match.group(2)
            self.assertNotIn(name, locked, f"kilitte yinelenen paket: {name}")
            locked[name] = version
        for name, version in direct.items():
            self.assertEqual(locked.get(name), version, f"{name} kilit sürümü uyuşmuyor")
        for transitive in (
            "brotli",
            "certifi",
            "charset-normalizer",
            "idna",
            "mutagen",
            "pycryptodomex",
            "pysocks",
            "python-xlib",
            "six",
            "urllib3",
            "websockets",
            "yt-dlp-ejs",
        ):
            self.assertIn(transitive, locked)
        self.assertNotIn("--extra-index-url", lock_text)
        self.assertNotIn("--find-links", lock_text)
        self.assertNotIn(" -e ", lock_text)
        self.assertNotIn("git+", lock_text)

    def test_python_deps_check_validates_locked_versions(self):
        import importlib.metadata as metadata

        bash = shutil.which("bash") or "bash"
        source = str(PROJECT_DIR / "deps.sh")
        requests_version = metadata.version("requests")
        script = (
            'source "$1"; shift; '
            'ABREK_PYTHON_MODULES="requests"; '
            'abrek_python_deps_check "$@"'
        )
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            good = root_path / "good.lock"
            good.write_text(
                f"requests[socks]=={requests_version} ; python_version >= '3.11' \\\n"
                f"    --hash=sha256:{'a' * 64}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [bash, "-c", script, "bash", source, sys.executable, str(good)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.strip(), "")

            bad = root_path / "bad.lock"
            bad.write_text(
                "requests==0.0.0 \\\n"
                f"    --hash=sha256:{'b' * 64}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [bash, "-c", script, "bash", source, sys.executable, str(bad)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("requests==0.0.0", result.stdout)

            missing = root_path / "missing.lock"
            result = subprocess.run(
                [bash, "-c", script, "bash", source, sys.executable, str(missing)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(result.stdout.strip())

    def test_update_script_uses_locked_installer_and_requires_python_311(self):
        text = (PROJECT_DIR / "guncelle.sh").read_text(encoding="utf-8")
        self.assertIn('abrek_python_version_ok "$PYTHON"', text)
        self.assertIn("ABREK_MIN_PYTHON_VERSION", text)
        self.assertIn(
            'abrek_install_python_requirements .venv/bin/python "$PROJECT_DIR/requirements.txt" --upgrade',
            text,
        )
        self.assertIn('abrek_python_deps_check .venv/bin/python', text)
        self.assertNotIn("pip install --upgrade yt-dlp", text)
        self.assertNotIn("pip install yt-dlp", text)

    def test_download_file_reports_failure_when_no_method_available(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            empty_bin = root_path / "bin"
            empty_bin.mkdir()
            dest = root_path / "out.txt"
            result = self._run_download(
                [str(root_path / "missing-python"), "https://example.invalid/x", str(dest), "10"],
                path=empty_bin,
            )
            self.assertNotEqual(result.returncode, 0)


class CiWorkflowTests(unittest.TestCase):
    def test_ci_uses_locked_hashed_requirements_and_deno_checks(self):
        path = PROJECT_DIR / ".github" / "workflows" / "ci.yml"
        if not path.is_file():
            self.skipTest("CI iş akışı bu kopyada yok")
        text = path.read_text(encoding="utf-8")
        self.assertIn("--require-hashes", text)
        self.assertIn("-r requirements.lock", text)
        self.assertNotIn("-r requirements.txt", text)
        self.assertNotIn("pip install --upgrade pip", text)
        self.assertIn("deno check", text)
        self.assertIn('python-version: ["3.11", "3.13", "3.14"]', text)


if __name__ == "__main__":
    unittest.main()
