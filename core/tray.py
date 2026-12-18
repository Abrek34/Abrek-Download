"""Linux sistem tepsisi köprüsü.

Öncelikle KDE Plasma, GNOME (AppIndicator uzantısı) ve diğer masaüstlerinin
doğrudan desteklediği StatusNotifierItem + DBusMenu protokolünü kullanır. Bu
protokol Gio üzerinden küçük bir D-Bus servisi olarak sunulur; böylece hem
Wayland hem X11 oturumlarında menülü bir tepsi simgesi elde edilir.

Gio/oturum veriyolu yoksa uygulama ``pystray`` yedeğine düşer.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

log = logging.getLogger("videoavci.tray")

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
WATCHER_IFACE = "org.kde.StatusNotifierWatcher"

SNI_XML = """<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <method name="ProvideXdgActivationToken">
      <arg name="token" type="s" direction="in"/>
    </method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
    <signal name="NewIconThemePath">
      <arg name="icon_theme_path" type="s"/>
    </signal>
  </interface>
</node>"""

MENU_XML = """<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{sv})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>"""

try:  # pragma: no cover - ortamda Gio yoksa yedek yol kullanılır
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    GIO_AVAILABLE = True
except Exception:  # pragma: no cover
    Gio = None
    GLib = None
    GIO_AVAILABLE = False


def native_tray_available() -> bool:
    """Oturum D-Bus'u ve Gio varsa StatusNotifierItem kullanılabilir."""
    if not GIO_AVAILABLE or not sys.platform.startswith("linux"):
        return False
    return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))


def _icon_pixmaps(icon_path: str | Path, sizes=(16, 22, 32, 48, 64)) -> list:
    """Simge dosyasını SNI'nin beklediği ARGB32 (ağ bayt sırası) verisine çevirir."""
    try:
        from PIL import Image
    except Exception:
        return []
    pixmaps: list = []
    try:
        source = Image.open(icon_path).convert("RGBA")
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
        for size in sizes:
            resized = source.resize((size, size), resampling)
            rgba = resized.tobytes("raw", "RGBA")
            argb = bytearray(len(rgba))
            argb[0::4] = rgba[3::4]
            argb[1::4] = rgba[0::4]
            argb[2::4] = rgba[1::4]
            argb[3::4] = rgba[2::4]
            pixmaps.append((size, size, bytes(argb)))
    except Exception:
        log.debug("Tepsi simgesi hazırlanamadı", exc_info=True)
        return []
    return pixmaps


class NativeSystemTray:
    """StatusNotifierItem + DBusMenu tabanlı menülü sistem tepsisi simgesi.

    ``items`` sırayla menü öğeleridir: ayraç için ``None``, eylemli öğe için
    ``(eylem_anahtarı, etiket)``. ``actions`` sözlüğü eylem anahtarını çağrılabilir
    bir işleve eşler. Eylemler D-Bus iş parçacığında çalıştırılır; arayüz
    işlemleri çağıran tarafın bunları ana iş parçacığına aktarması beklenir.
    """

    def __init__(
        self,
        title: str,
        icon_path: str | Path,
        items: list,
        actions: dict,
        subtitle: str = "",
        app_id: str = "abrek-download",
    ) -> None:
        if not GIO_AVAILABLE:
            raise RuntimeError("Gio/GLib kullanılamıyor")
        self.title = str(title)
        self.subtitle = str(subtitle)
        self.actions = dict(actions)
        self._revision = 1
        self._connection = None
        self._loop = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._error: Exception | None = None
        self._menu: dict[int, dict] = {
            0: {"properties": {"children-display": GLib.Variant("s", "submenu")}, "children": []}
        }
        next_id = 1
        for entry in items or []:
            item_id = next_id
            next_id += 1
            if entry is None:
                props = {
                    "type": GLib.Variant("s", "separator"),
                    "visible": GLib.Variant("b", True),
                }
                item = {"properties": props, "children": [], "action": None}
            else:
                action_key, label = entry
                props = {
                    "label": GLib.Variant("s", str(label)),
                    "type": GLib.Variant("s", "standard"),
                    "enabled": GLib.Variant("b", True),
                    "visible": GLib.Variant("b", True),
                }
                item = {"properties": props, "children": [], "action": str(action_key)}
            self._menu[item_id] = item
            self._menu[0]["children"].append(item_id)

        pixmaps = _icon_pixmaps(icon_path)
        self._sni_properties = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", str(app_id)),
            "Title": GLib.Variant("s", self.title),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconThemePath": GLib.Variant("s", ""),
            "IconName": GLib.Variant("s", ""),
            "IconPixmap": GLib.Variant("a(iiay)", pixmaps),
            "OverlayIconName": GLib.Variant("s", ""),
            "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionIconName": GLib.Variant("s", ""),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], self.title, self.subtitle)),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH),
        }
        self._menu_properties = {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }

    # ------------------------------------------------------------------ yaşam döngüsü
    @property
    def has_menu(self) -> bool:
        return True

    @property
    def backend_name(self) -> str:
        return "statusnotifier"

    def start(self, timeout: float = 2.5) -> None:
        if self._thread is not None:
            return
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._thread_main,
            args=(ready,),
            name="videoavci-tray",
            daemon=True,
        )
        self._thread.start()
        if not ready.wait(max(0.1, float(timeout))):
            raise RuntimeError("Sistem tepsisi kaydı zaman aşımına uğradı")
        if self._error is not None or not self._started:
            raise RuntimeError(str(self._error or "Sistem tepsisi başlatılamadı"))

    def stop(self) -> None:
        loop = self._loop
        if loop is not None:
            try:
                loop.quit()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)

    def _thread_main(self, ready: threading.Event) -> None:
        connection = None
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            if connection is None:
                raise RuntimeError("D-Bus oturum veriyolu bulunamadı")
            self._connection = connection
            sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
            menu_info = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
            connection.register_object(
                SNI_PATH,
                sni_info,
                self._on_sni_method,
                self._on_sni_get_property,
                None,
            )
            connection.register_object(
                MENU_PATH,
                menu_info,
                self._on_menu_method,
                self._on_menu_get_property,
                None,
            )
            connection.call_sync(
                WATCHER_NAME,
                WATCHER_PATH,
                WATCHER_IFACE,
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (SNI_PATH,)),
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
            self._loop = GLib.MainLoop.new(None, False)
            self._started = True
            ready.set()
            self._loop.run()
        except Exception as exc:
            self._error = exc
            log.info("StatusNotifierItem başlatılamadı: %s", exc)
        finally:
            self._started = False
            ready.set()
            self._connection = None
            if connection is not None:
                try:
                    connection.close_sync(None)
                except Exception:
                    pass

    # ------------------------------------------------------------------ SNI
    def _on_sni_get_property(self, connection, sender, path, iface, name, *_rest):
        return self._sni_properties.get(name)

    def _on_sni_method(self, connection, sender, path, iface, method, params, invocation):
        try:
            if method in {"Activate", "SecondaryActivate"}:
                self._run_action("show")
            # ContextMenu, Scroll ve ProvideXdgActivationToken yan etkisizdir.
            invocation.return_value(None)
        except Exception as exc:
            log.exception("StatusNotifierItem yöntemi başarısız: %s", method)
            try:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))
            except Exception:
                pass

    # ------------------------------------------------------------------ DBusMenu
    def _on_menu_get_property(self, connection, sender, path, iface, name, *_rest):
        return self._menu_properties.get(name)

    def _item_properties(self, item_id: int, names=None) -> dict:
        item = self._menu.get(int(item_id))
        if item is None:
            return {}
        props = dict(item["properties"])
        if names:
            allowed = set(names)
            props = {key: value for key, value in props.items() if key in allowed}
        return props

    def _layout_tuple(self, item_id: int, depth: int, names=None) -> tuple:
        item = self._menu.get(int(item_id))
        if item is None:
            return (int(item_id), {}, [])
        props = self._item_properties(item_id, names)
        children: list = []
        if depth != 0:
            child_depth = depth - 1 if depth > 0 else depth
            for child_id in item["children"]:
                child = self._layout_tuple(child_id, child_depth, names)
                children.append(GLib.Variant("v", GLib.Variant("(ia{sv}av)", child)))
        return (int(item_id), props, children)

    def _layout_variant(self, parent_id: int = 0, depth: int = -1, names=None):
        layout = self._layout_tuple(parent_id, depth, names)
        return GLib.Variant("(u(ia{sv}av))", (self._revision, layout))

    def _activate_item(self, item_id: int) -> bool:
        item = self._menu.get(int(item_id))
        if not item or not item.get("action"):
            return False
        self._run_action(item["action"])
        return True

    def _run_action(self, action_key: str) -> None:
        callback = self.actions.get(action_key)
        if not callable(callback):
            return
        try:
            callback()
        except Exception:
            log.exception("Tepsi eylemi başarısız: %s", action_key)

    def _on_menu_method(self, connection, sender, path, iface, method, params, invocation):
        try:
            if method == "GetLayout":
                parent_id, depth, names = params.unpack()
                names = [str(name) for name in (names or [])]
                invocation.return_value(self._layout_variant(parent_id, depth, names))
                return
            if method == "GetGroupProperties":
                ids, names = params.unpack()
                names = [str(name) for name in (names or [])]
                wanted = [int(item_id) for item_id in (ids or [])]
                if not wanted:
                    wanted = sorted(self._menu)
                entries = [
                    (item_id, self._item_properties(item_id, names))
                    for item_id in wanted
                    if item_id in self._menu
                ]
                invocation.return_value(GLib.Variant("(a(ia{sv}))", (entries,)))
                return
            if method == "GetProperty":
                item_id, name = params.unpack()
                props = self._item_properties(item_id)
                value = props.get(str(name))
                if value is None:
                    invocation.return_dbus_error(
                        "com.canonical.dbusmenu.Error",
                        f"Bilinmeyen özellik: {name}",
                    )
                    return
                invocation.return_value(GLib.Variant("(v)", (value,)))
                return
            if method == "Event":
                item_id, event_id, _data, _timestamp = params.unpack()
                if str(event_id) == "clicked":
                    self._activate_item(item_id)
                invocation.return_value(None)
                return
            if method == "EventGroup":
                (events,) = params.unpack()
                failed: list[int] = []
                for event in events or []:
                    try:
                        item_id, event_id = int(event[0]), str(event[1])
                    except Exception:
                        continue
                    if event_id == "clicked" and not self._activate_item(item_id):
                        item = self._menu.get(item_id)
                        if item is None:
                            failed.append(item_id)
                invocation.return_value(GLib.Variant("(ai)", (failed,)))
                return
            if method == "AboutToShow":
                invocation.return_value(GLib.Variant("(b)", (False,)))
                return
            if method == "AboutToShowGroup":
                invocation.return_value(GLib.Variant("(aiai)", ([], [])))
                return
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", str(method)
            )
        except Exception as exc:
            log.exception("DBusMenu yöntemi başarısız: %s", method)
            try:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))
            except Exception:
                pass
