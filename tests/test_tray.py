"""StatusNotifierItem / DBusMenu tepsi köprüsü testleri."""

from __future__ import annotations

import builtins
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

from core import tray as tray_module

try:
    from gi.repository import GLib
except Exception:  # pragma: no cover
    GLib = None


class FakeInvocation:
    def __init__(self):
        self.value = None
        self.error = None
        self.returned = False

    def return_value(self, value):
        self.value = value
        self.returned = True

    def return_dbus_error(self, name, message):
        self.error = (name, message)


MENU_ITEMS = [
    ("show", "Göster"),
    ("open_folder", "Klasörü aç"),
    None,
    ("pause_all", "Tümünü duraklat"),
    ("resume_all", "Tümünü sürdür"),
    None,
    ("quit", "Çıkış"),
]


@unittest.skipUnless(tray_module.GIO_AVAILABLE, "Gio/GLib yok")
class NativeTrayMenuTests(unittest.TestCase):
    def setUp(self):
        self.calls: list[str] = []
        actions = {
            key: (lambda k=key: self.calls.append(k))
            for key in ("show", "open_folder", "pause_all", "resume_all", "quit")
        }
        self.tray = tray_module.NativeSystemTray(
            "Abrek Download",
            tray_module.Path(tray_module.__file__).resolve().parents[1] / "assets" / "icon-64.png",
            MENU_ITEMS,
            actions,
            subtitle="Video indirici",
        )

    def _call_menu(self, method, params):
        inv = FakeInvocation()
        self.tray._on_menu_method(None, None, "/MenuBar", "com.canonical.dbusmenu", method, params, inv)
        return inv

    def test_layout_contains_localized_items_and_separators(self):
        inv = self._call_menu("GetLayout", GLib.Variant("(iias)", (0, -1, [])))
        self.assertTrue(inv.returned)
        self.assertIsNone(inv.error)
        revision, layout = inv.value.unpack()
        self.assertEqual(revision, 1)
        root_id, root_props, children = layout
        self.assertEqual(root_id, 0)
        self.assertEqual(root_props.get("children-display"), "submenu")
        ids = [child[0] for child in children]
        labels = [child[1].get("label") for child in children]
        types = [child[1].get("type") for child in children]
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(labels[0], "Göster")
        self.assertEqual(labels[1], "Klasörü aç")
        self.assertEqual(types[2], "separator")
        self.assertEqual(labels[3], "Tümünü duraklat")
        self.assertEqual(labels[4], "Tümünü sürdür")
        self.assertEqual(types[5], "separator")
        self.assertEqual(labels[6], "Çıkış")

    def test_layout_respects_depth_and_property_filter(self):
        inv = self._call_menu("GetLayout", GLib.Variant("(iias)", (0, 0, ["label"])))
        _revision, (_root_id, _props, children) = inv.value.unpack()
        self.assertEqual(children, [])
        inv = self._call_menu("GetLayout", GLib.Variant("(iias)", (0, -1, ["label"])))
        _revision, (_root_id, _props, children) = inv.value.unpack()
        first_props = children[0][1]
        self.assertEqual(set(first_props), {"label"})
        self.assertEqual(first_props["label"], "Göster")

    def test_event_clicked_runs_action_and_separator_is_ignored(self):
        for item_id, expected in ((1, "show"), (2, "open_folder"), (4, "pause_all"), (5, "resume_all"), (7, "quit")):
            inv = self._call_menu(
                "Event",
                GLib.Variant("(isvu)", (item_id, "clicked", GLib.Variant("s", ""), 0)),
            )
            self.assertTrue(inv.returned)
            self.assertEqual(self.calls[-1], expected)
        self._call_menu(
            "Event",
            GLib.Variant("(isvu)", (3, "clicked", GLib.Variant("s", ""), 0)),
        )
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.calls, ["show", "open_folder", "pause_all", "resume_all", "quit"])

    def test_event_group_returns_only_unknown_ids(self):
        events = [
            (1, "clicked", GLib.Variant("s", ""), 0),
            (99, "clicked", GLib.Variant("s", ""), 0),
        ]
        inv = self._call_menu("EventGroup", GLib.Variant("(a(isvu))", (events,)))
        self.assertEqual(inv.value.unpack(), ([99],))
        self.assertEqual(self.calls, ["show"])

    def test_group_properties_and_get_property(self):
        inv = self._call_menu(
            "GetGroupProperties",
            GLib.Variant("(aias)", ([1, 3], [])),
        )
        entries = inv.value.unpack()[0]
        props_by_id = {item_id: props for item_id, props in entries}
        self.assertEqual(props_by_id[1]["label"], "Göster")
        self.assertEqual(props_by_id[3]["type"], "separator")

        inv = self._call_menu("GetProperty", GLib.Variant("(is)", (7, "label")))
        self.assertEqual(inv.value.unpack(), ("Çıkış",))
        inv = self._call_menu("GetProperty", GLib.Variant("(is)", (7, "missing")))
        self.assertIsNotNone(inv.error)

    def test_about_to_show_and_about_to_show_group(self):
        self.assertEqual(
            self._call_menu("AboutToShow", GLib.Variant("(i)", (0,))).value.unpack(),
            (False,),
        )
        self.assertEqual(
            self._call_menu("AboutToShowGroup", GLib.Variant("(ai)", ([1, 2],))).value.unpack(),
            ([], []),
        )

    def test_sni_properties_and_actions(self):
        props = self.tray._sni_properties
        self.assertEqual(props["Category"].unpack(), "ApplicationStatus")
        self.assertEqual(props["Id"].unpack(), "abrek-download")
        self.assertEqual(props["Title"].unpack(), "Abrek Download")
        self.assertEqual(props["Menu"].unpack(), "/MenuBar")
        self.assertFalse(props["ItemIsMenu"].unpack())
        icon_type = props["IconPixmap"].get_type_string()
        self.assertEqual(icon_type, "a(iiay)")
        if props["IconPixmap"].n_children():
            width, height, data = props["IconPixmap"].unpack()[0]
            self.assertEqual(width, height)
            self.assertEqual(len(data), width * height * 4)
        inv = FakeInvocation()
        self.tray._on_sni_method(
            None, None, "/StatusNotifierItem", "org.kde.StatusNotifierItem",
            "Activate", GLib.Variant("(ii)", (0, 0)), inv,
        )
        self.assertTrue(inv.returned)
        self.assertEqual(self.calls, ["show"])

    def test_tooltip_and_menu_properties(self):
        tip = self.tray._sni_properties["ToolTip"].unpack()
        self.assertEqual(tip[2], "Abrek Download")
        self.assertEqual(tip[3], "Video indirici")
        self.assertEqual(self.tray._menu_properties["Version"].unpack(), 3)
        self.assertEqual(self.tray._menu_properties["TextDirection"].unpack(), "ltr")

    def test_native_tray_requires_session_bus(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
            self.assertFalse(tray_module.native_tray_available())
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/fake"}):
            if tray_module.GIO_AVAILABLE:
                self.assertTrue(tray_module.native_tray_available())

    def test_stop_without_start_is_safe(self):
        self.tray.stop()


class TrayFallbackPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module

    @staticmethod
    def fake_pystray(module_name: str, has_menu: bool):
        module = types.ModuleType("pystray")

        class Icon:
            __module__ = module_name
            HAS_MENU = has_menu

            def __init__(self, name, image, title, menu):
                self.name = name
                self.image = image
                self.title = title
                self.menu = menu

            def run(self):
                return None

        class MenuItem:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs

        class Menu:
            SEPARATOR = object()

            def __init__(self, *items):
                self.items = items

        module.Icon = Icon
        module.MenuItem = MenuItem
        module.Menu = Menu
        return module

    def test_should_hide_to_tray_requires_menu_capable_tray(self):
        icon = object()
        policy = self.app.should_hide_to_tray
        self.assertTrue(
            policy(
                force_quit=False,
                tray_icon=icon,
                tray_has_menu=True,
                close_to_tray=True,
            )
        )
        self.assertFalse(
            policy(
                force_quit=True,
                tray_icon=icon,
                tray_has_menu=True,
                close_to_tray=True,
            )
        )
        self.assertFalse(
            policy(
                force_quit=False,
                tray_icon=None,
                tray_has_menu=True,
                close_to_tray=True,
            )
        )
        self.assertFalse(
            policy(
                force_quit=False,
                tray_icon=icon,
                tray_has_menu=False,
                close_to_tray=True,
            )
        )
        self.assertFalse(
            policy(
                force_quit=False,
                tray_icon=icon,
                tray_has_menu=True,
                close_to_tray=False,
            )
        )

    def test_pystray_backend_capabilities(self):
        gtk = self.fake_pystray("pystray._gtk", True)
        xorg = self.fake_pystray("pystray._xorg", False)
        self.assertEqual(self.app._pystray_backend_name(gtk), "gtk")
        self.assertTrue(self.app._pystray_has_menu(gtk))
        self.assertEqual(self.app._pystray_backend_name(xorg), "xorg")
        self.assertFalse(self.app._pystray_has_menu(xorg))
        self.assertEqual(self.app._pystray_backend_name(object()), "pystray")
        self.assertFalse(self.app._pystray_has_menu(object()))

    def test_load_tray_modules_default_success(self):
        fake = self.fake_pystray("pystray._gtk", True)
        real_import = builtins.__import__
        attempts = []

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "pystray":
                attempts.append(
                    (
                        os.environ.get("PYSTRAY_BACKEND"),
                        os.environ.get("GDK_BACKEND"),
                    )
                )
                return fake
            return real_import(name, globals, locals, fromlist, level)

        saved = {
            key: value
            for key, value in sys.modules.items()
            if key == "pystray" or key.startswith("pystray.")
        }
        try:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "DISPLAY": ":99",
                        "PYSTRAY_BACKEND": "appindicator",
                        "GDK_BACKEND": "wayland",
                    },
                ),
                mock.patch.object(builtins, "__import__", side_effect=fake_import),
            ):
                module, image = self.app._load_tray_modules()
                self.assertEqual(os.environ.get("PYSTRAY_BACKEND"), "appindicator")
                self.assertEqual(os.environ.get("GDK_BACKEND"), "wayland")
        finally:
            for key in list(sys.modules):
                if key == "pystray" or key.startswith("pystray."):
                    sys.modules.pop(key, None)
            sys.modules.update(saved)
        self.assertIs(module, fake)
        self.assertIsNotNone(image)
        self.assertEqual(attempts, [("appindicator", "wayland")])

    def test_load_tray_modules_falls_back_gtk_then_xorg_and_restores_env(self):
        fake = self.fake_pystray("pystray._xorg", False)
        real_import = builtins.__import__
        attempts = []

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "pystray":
                attempts.append(
                    (
                        os.environ.get("PYSTRAY_BACKEND"),
                        os.environ.get("GDK_BACKEND"),
                    )
                )
                if os.environ.get("PYSTRAY_BACKEND") == "xorg":
                    return fake
                raise ImportError("arka uç yok")
            return real_import(name, globals, locals, fromlist, level)

        saved = {
            key: value
            for key, value in sys.modules.items()
            if key == "pystray" or key.startswith("pystray.")
        }
        try:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "DISPLAY": ":99",
                        "PYSTRAY_BACKEND": "orijinal",
                        "GDK_BACKEND": "wayland",
                    },
                ),
                mock.patch.object(builtins, "__import__", side_effect=fake_import),
            ):
                module, _image = self.app._load_tray_modules()
                self.assertEqual(os.environ.get("PYSTRAY_BACKEND"), "orijinal")
                self.assertEqual(os.environ.get("GDK_BACKEND"), "wayland")
        finally:
            for key in list(sys.modules):
                if key == "pystray" or key.startswith("pystray."):
                    sys.modules.pop(key, None)
            sys.modules.update(saved)
        self.assertIs(module, fake)
        self.assertEqual(
            attempts,
            [
                ("orijinal", "wayland"),
                ("gtk", "x11"),
                ("xorg", "wayland"),
            ],
        )

    def test_load_tray_modules_without_display_does_not_try_x11_backends(self):
        real_import = builtins.__import__
        attempts = []

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "pystray":
                attempts.append(
                    (
                        os.environ.get("PYSTRAY_BACKEND"),
                        os.environ.get("GDK_BACKEND"),
                    )
                )
                raise ImportError("pystray yok")
            return real_import(name, globals, locals, fromlist, level)

        with (
            mock.patch.dict(
                os.environ,
                {
                    "DISPLAY": "",
                    "PYSTRAY_BACKEND": "orijinal",
                    "GDK_BACKEND": "wayland",
                },
            ),
            mock.patch.object(builtins, "__import__", side_effect=fake_import),
        ):
            module, image = self.app._load_tray_modules()
        self.assertIsNone(module)
        self.assertIsNone(image)
        self.assertEqual(attempts, [("orijinal", "wayland")])

    def test_start_tray_uses_native_sni_when_available(self):
        fake_app = SimpleNamespace(
            _tray_icon=None,
            _tray_backend="",
            _tray_has_menu=False,
            _force_quit=False,
            manager=SimpleNamespace(pause_all=lambda: None, resume_all=lambda: None),
            post=lambda callback: None,
            _show_from_tray=lambda: None,
            open_download_folder=lambda: None,
            on_close=lambda: None,
        )
        native = SimpleNamespace(
            start=mock.Mock(),
            stop=mock.Mock(),
            backend_name="statusnotifier",
            has_menu=True,
        )
        with (
            mock.patch.object(self.app, "native_tray_available", return_value=True),
            mock.patch.object(
                self.app, "NativeSystemTray", return_value=native
            ) as native_cls,
            mock.patch.object(self.app, "TRAY_AVAILABLE", False),
        ):
            self.app.VideoAvciApp._start_tray(fake_app)
        native_cls.assert_called_once()
        native.start.assert_called_once()
        self.assertIs(fake_app._tray_icon, native)
        self.assertEqual(fake_app._tray_backend, "statusnotifier")
        self.assertTrue(fake_app._tray_has_menu)

    def test_start_tray_falls_back_to_pystray_when_native_fails(self):
        fake_app = SimpleNamespace(
            _tray_icon=None,
            _tray_backend="",
            _tray_has_menu=False,
            _force_quit=False,
            manager=SimpleNamespace(pause_all=lambda: None, resume_all=lambda: None),
            post=lambda callback: None,
            _show_from_tray=lambda: None,
            open_download_folder=lambda: None,
            on_close=lambda: None,
        )
        fake_pystray = self.fake_pystray("pystray._xorg", False)
        fake_image = SimpleNamespace(open=mock.Mock(return_value=object()))
        with (
            mock.patch.object(self.app, "native_tray_available", return_value=True),
            mock.patch.object(
                self.app,
                "NativeSystemTray",
                side_effect=RuntimeError("StatusNotifierWatcher yok"),
            ) as native_cls,
            mock.patch.object(self.app, "TRAY_AVAILABLE", True),
            mock.patch.object(self.app, "pystray", fake_pystray),
            mock.patch.object(self.app, "PILImage", fake_image),
            mock.patch.object(self.app.threading, "Thread") as thread_cls,
        ):
            self.app.VideoAvciApp._start_tray(fake_app)
        native_cls.assert_called_once()
        self.assertIsNotNone(fake_app._tray_icon)
        self.assertEqual(fake_app._tray_backend, "xorg")
        self.assertFalse(fake_app._tray_has_menu)
        thread_cls.assert_called_once()
        thread_cls.return_value.start.assert_called_once()
        self.assertFalse(
            self.app.should_hide_to_tray(
                force_quit=fake_app._force_quit,
                tray_icon=fake_app._tray_icon,
                tray_has_menu=fake_app._tray_has_menu,
                close_to_tray=True,
            )
        )


if __name__ == "__main__":
    unittest.main()
