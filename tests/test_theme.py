"""Tema paleti ve profil okuma güvenliği testleri."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HAS_TKINTER = importlib.util.find_spec("tkinter") is not None

if HAS_TKINTER:
    from ui import theme


@unittest.skipUnless(HAS_TKINTER, "tkinter yok")
class ThemePaletteTests(unittest.TestCase):
    def test_palette_globals_are_explicitly_assigned(self):
        source = Path(theme.__file__).read_text(encoding="utf-8")
        self.assertNotIn("globals()", source)
        self.assertEqual(len(theme.DARK), 30)
        self.assertEqual(set(theme.DARK), set(theme.LIGHT))
        palette = theme._palette
        for key in theme.DARK:
            with self.subTest(key=key):
                self.assertIn(f'{key} = _palette["{key}"]', source)
                self.assertEqual(getattr(theme, key), palette[key])

    def test_reload_applies_light_and_dark_palette_to_module_globals(self):
        previous = os.environ.get("ABREK_THEME")
        try:
            with mock.patch.dict(os.environ, {"ABREK_THEME": "light"}):
                module = importlib.reload(theme)
                self.assertEqual(module._palette, module.LIGHT)
                for key in module.LIGHT:
                    self.assertEqual(getattr(module, key), module.LIGHT[key])
            with mock.patch.dict(os.environ, {"ABREK_THEME": "dark"}):
                module = importlib.reload(theme)
                self.assertEqual(module._palette, module.DARK)
                for key in module.DARK:
                    self.assertEqual(getattr(module, key), module.DARK[key])
        finally:
            if previous is None:
                os.environ.pop("ABREK_THEME", None)
            else:
                os.environ["ABREK_THEME"] = previous
            importlib.reload(theme)

    def test_selected_theme_tolerates_invalid_profile_and_uses_narrow_except(self):
        import inspect

        source = inspect.getsource(theme._selected_theme)
        self.assertIn("except (OSError, ValueError, UnicodeError):", source)
        self.assertNotIn("except Exception", source)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            invalid = root / "invalid.json"
            invalid.write_bytes(b"\xff\xfe\x00bozuk")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ABREK_THEME", None)
                with mock.patch.object(theme, "CONFIG_FILE", invalid):
                    self.assertEqual(theme._selected_theme(), "dark")

            malformed = root / "malformed.json"
            malformed.write_text("{bozuk", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ABREK_THEME", None)
                with mock.patch.object(theme, "CONFIG_FILE", malformed):
                    self.assertEqual(theme._selected_theme(), "dark")

            light = root / "settings.json"
            light.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ABREK_THEME", None)
                with mock.patch.object(theme, "CONFIG_FILE", light):
                    self.assertEqual(theme._selected_theme(), "light")

            with mock.patch.dict(os.environ, {"ABREK_THEME": "light"}):
                with mock.patch.object(theme, "CONFIG_FILE", malformed):
                    self.assertEqual(theme._selected_theme(), "light")


if __name__ == "__main__":
    unittest.main()
