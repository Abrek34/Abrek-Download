#!/usr/bin/env python3
"""Abrek Download — tarayıcı eklentisiyle çalışan Linux video indirici."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import messagebox


def _pystray_backend_name(module) -> str:
    """pystray arka uç adını (ör. ``appindicator``, ``gtk``, ``xorg``) döner."""
    icon_cls = getattr(module, "Icon", None)
    module_name = str(getattr(icon_cls, "__module__", "") or "")
    if module_name:
        return module_name.rsplit(".", 1)[-1].lstrip("_") or "pystray"
    return "pystray"


def _pystray_has_menu(module) -> bool:
    """pystray arka ucunun menü sunup sunmadığını döner.

    Örneğin ``xorg`` arka ucu yalnızca tıklamayı destekler (``HAS_MENU=False``);
    bu durumda "kapatınca tepsiye gizle" davranışı güvenli biçimde kapatmaya
    döner çünkü kullanıcı menüdeki Çıkış'a ulaşamaz.
    """
    icon_cls = getattr(module, "Icon", None)
    return bool(getattr(icon_cls, "HAS_MENU", False))


def should_hide_to_tray(
    *,
    force_quit: bool,
    tray_icon,
    tray_has_menu: bool,
    close_to_tray: bool,
) -> bool:
    """Pencere kapatılırken tepsiye gizlenilip gizlenilmeyeceğine karar verir."""
    return bool(
        not force_quit
        and tray_icon is not None
        and tray_has_menu
        and close_to_tray
    )


def _load_tray_modules():
    """Sistem tepsisi kütüphanelerini yükler; menülü yedek arka uçları dener.

    Önce pystray'nin varsayılan arka ucu (Ayatana AppIndicator) denenir.
    Bu paket yoksa (ör. KDE Wayland) Gtk.StatusIcon tabanlı ``gtk`` arka ucu
    X11/XWayland üzerinden menü desteğiyle kullanılır; o da mümkün değilse
    yalnızca tıklamayla pencereyi gösteren ``xorg`` arka ucuna düşülür.
    """
    try:
        import pystray as _pystray
        from PIL import Image as _PILImage

        return _pystray, _PILImage
    except Exception:
        pass
    if os.name != "posix" or not os.environ.get("DISPLAY"):
        return None, None
    old_gdk = os.environ.get("GDK_BACKEND")
    old_backend = os.environ.get("PYSTRAY_BACKEND")
    try:
        for backend_name in ("gtk", "xorg"):
            for key in [name for name in sys.modules if name == "pystray" or name.startswith("pystray.")]:
                sys.modules.pop(key, None)
            os.environ["PYSTRAY_BACKEND"] = backend_name
            if backend_name == "gtk":
                os.environ["GDK_BACKEND"] = "x11"
            elif old_gdk is None:
                os.environ.pop("GDK_BACKEND", None)
            else:
                os.environ["GDK_BACKEND"] = old_gdk
            try:
                import pystray as _pystray
                from PIL import Image as _PILImage

                return _pystray, _PILImage
            except Exception:
                continue
        return None, None
    finally:
        if old_gdk is None:
            os.environ.pop("GDK_BACKEND", None)
        else:
            os.environ["GDK_BACKEND"] = old_gdk
        if old_backend is None:
            os.environ.pop("PYSTRAY_BACKEND", None)
        else:
            os.environ["PYSTRAY_BACKEND"] = old_backend


pystray, PILImage = _load_tray_modules()
TRAY_AVAILABLE = pystray is not None and PILImage is not None

from core.binaries import find_ffmpeg
from core.config import (
    API_HOST,
    API_PORT,
    APP_NAME,
    LOG_DIR,
    PROJECT_DIR,
    STATE_DIR,
    VERSION,
    Config,
    ensure_dirs,
)
from core.manager import DownloadManager
from core.server import ApiServer
from core.tray import NativeSystemTray, native_tray_available
from core.i18n import t
from core.utils import (
    first_url_argument,
    human_speed,
    is_http_url,
    open_in_file_manager,
    open_path,
    redact_text,
)
from ui import theme
from ui.captures import CapturesPage
from ui.downloads import DownloadsPage
from ui.extension import ExtensionPage
from ui.settings import SettingsPage
from ui.welcome import WelcomeDialog, show_quick_guide
from ui.theme import (
    ACCENT,
    BG,
    BG_SOFT,
    BORDER,
    BORDER_LIGHT,
    CARD,
    CARD_ALT,
    GREEN,
    MUTED,
    RED,
    RED_SOFT,
    SIDEBAR,
    TEXT,
    TEXT_DIM,
    YELLOW,
    font,
    make_button,
    rounded_rect,
    setup_style,
)
from ui.widgets import ScrollFrame, show_details_dialog

log = logging.getLogger("videoavci.app")

PAGE_META = {
    "downloads": (t("nav.downloads"), t("page.downloads.subtitle")),
    "captures": (t("nav.captures"), t("page.captures.subtitle")),
    "extension": (t("nav.extension"), t("page.extension.subtitle")),
    "settings": (t("nav.settings"), t("page.settings.subtitle")),
}

NAV_ITEMS = [
    ("downloads", t("nav.downloads"), "↓"),
    ("captures", t("nav.captures"), "◎"),
    ("extension", t("nav.extension"), "◈"),
    ("settings", t("nav.settings"), "⚙"),
]


class RedactingFormatter(logging.Formatter):
    """Günlük kayıtlarındaki URL belirteçlerini ve hassas başlıkları maskeler."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


class SecureRotatingFileHandler(RotatingFileHandler):
    """Günlük dosyasını yalnızca sahibinin okuyabileceği 0600 izniyle açar."""

    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        descriptor = os.open(self.baseFilename, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
        return os.fdopen(
            descriptor,
            self.mode,
            encoding=self.encoding,
            errors=self.errors,
        )


def setup_logging() -> None:
    ensure_dirs()
    try:
        os.chmod(LOG_DIR, 0o700)
    except OSError:
        pass
    root_logger = logging.getLogger()
    if getattr(root_logger, "_videoavci_configured", False):
        return
    root_logger.setLevel(logging.INFO)
    formatter = RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = SecureRotatingFileHandler(
        LOG_DIR / "app.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root_logger.addHandler(console)
    root_logger._videoavci_configured = True


class VideoAvciApp(tk.Tk):
    def __init__(
        self,
        config: Config,
        manager: DownloadManager,
        server: ApiServer | None,
        server_error: str = "",
    ):
        super().__init__(className="AbrekDownload")
        self.cfg = config
        self.manager = manager
        self.server = server
        self.server_error = server_error
        self._closing = False
        self._closed_cleanly = False
        self._queue: queue.Queue = queue.Queue()
        self._last_snapshot: dict | None = None
        self._last_capture_count: int | None = None
        self._active_page = "downloads"
        self._nav_counts = {"downloads": 0, "captures": 0}
        self._toast_after = None
        self._force_quit = False
        self._tray_hint_shown = False
        # Önceki oturumda tamamlanan/hatalı görevler için açılışta tekrar
        # bildirim gönderme; yalnızca bu oturumda bitenleri bildir.
        startup_tasks = manager.snapshot().get("tasks", [])
        self._notified_completed: set[str] = {
            str(task.get("id"))
            for task in startup_tasks
            if task.get("status") == "completed"
        }
        self._notified_failed: set[str] = {
            str(task.get("id"))
            for task in startup_tasks
            if task.get("status") == "error"
        }
        self._tray_icon = None
        self._tray_backend = ""
        self._tray_has_menu = False
        self._last_clipboard = ""

        self.title(t("app.title"))
        self.configure(bg=BG)
        self.minsize(980, 620)
        try:
            dpi = float(self.winfo_fpixels("1i"))
            if dpi >= 120:
                self.tk.call("tk", "scaling", max(1.0, dpi / 72.0))
        except Exception:
            pass
        self._set_initial_geometry()
        self._load_icon()
        setup_style(self)

        self._build_layout()
        self._bind_events()
        self.show_page("downloads")
        self._start_tray()
        self._paint_api_status(server is not None)
        if server is None:
            self._update_banner()

        self.after(120, self._drain_queue)
        self.after(500, self._poll)
        self.after(1500, self._poll_clipboard)
        self.after(450, self._maybe_show_welcome)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------------ pencere
    def _set_initial_geometry(self) -> None:
        geometry = str(self.cfg.get("window_geometry") or "").strip()
        if re.fullmatch(r"\d{3,5}x\d{3,5}([+-]-?\d+[+-]-?\d+)?", geometry):
            self.geometry(geometry)
            return
        self.update_idletasks()
        width, height = 1200, 780
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 16)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _load_icon(self) -> None:
        icon_path = PROJECT_DIR / "assets" / "icon-256.png"
        try:
            self._icon = tk.PhotoImage(file=str(icon_path))
            self.iconphoto(True, self._icon)
        except Exception:
            log.debug("Pencere simgesi yüklenemedi", exc_info=True)

    # ------------------------------------------------------------------ yerleşim
    def _build_layout(self) -> None:
        self._build_sidebar()

        self.main = tk.Frame(self, bg=BG)
        self.main.pack(side="left", fill="both", expand=True)

        self.header = tk.Frame(self.main, bg=BG)
        self.header.pack(fill="x", padx=26, pady=(20, 0))

        left = tk.Frame(self.header, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        self.page_title = tk.Label(left, text=t("nav.downloads"), bg=BG, fg=TEXT, font=font(20, "bold"), anchor="w")
        self.page_title.pack(fill="x")
        self.page_subtitle = tk.Label(left, text="", bg=BG, fg=MUTED, font=font(9), anchor="w")
        self.page_subtitle.pack(fill="x", pady=(3, 0))

        self.stats_label = tk.Label(
            self.header,
            text=f"● {t('stats.active', count=0)}",
            bg=CARD,
            fg=TEXT_DIM,
            font=font(9),
            padx=13,
            pady=8,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.stats_label.pack(side="right", anchor="n", padx=(0, 10))

        self.help_button = make_button(
            self.header,
            t("help.button"),
            self.show_help,
            kind="ghost",
            size=9,
            bg=BG,
        )
        self.help_button.pack(side="right", anchor="n")

        self.header_sep = tk.Frame(self.main, bg=BORDER, height=1)
        self.header_sep.pack(fill="x", padx=26, pady=(16, 0))

        self.banner = tk.Frame(
            self.main,
            bg=RED_SOFT,
            highlightthickness=1,
            highlightbackground=BORDER_LIGHT,
        )
        banner_inner = tk.Frame(self.banner, bg=RED_SOFT)
        banner_inner.pack(fill="x", padx=14, pady=9)
        self.banner_label = tk.Label(
            banner_inner,
            text="",
            bg=RED_SOFT,
            fg=RED,
            font=font(9),
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.banner_label.pack(side="left", fill="x", expand=True)
        make_button(
            banner_inner,
            t("banner.retry"),
            self.retry_server,
            kind="ghost",
            size=8,
            bg=RED_SOFT,
        ).pack(side="right", padx=(12, 0))

        self.content = tk.Frame(self.main, bg=BG)
        self.content.pack(fill="both", expand=True, padx=26, pady=(14, 20))
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self.pages = {
            "downloads": DownloadsPage(self.content, self),
            "captures": CapturesPage(self.content, self),
            "extension": ExtensionPage(self.content, self),
            "settings": SettingsPage(self.content, self),
        }
        for page in self.pages.values():
            page.grid(row=0, column=0, sticky="nsew")

        self._update_banner()

        self.toast_label = tk.Label(
            self,
            text="",
            bg=CARD_ALT,
            fg=TEXT,
            font=font(9),
            padx=14,
            pady=9,
            justify="left",
            wraplength=430,
            highlightthickness=1,
            highlightbackground=BORDER,
        )

    def _build_sidebar(self) -> None:
        sidebar = tk.Frame(self, bg=SIDEBAR, width=260)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self.sidebar = sidebar

        inner = tk.Frame(sidebar, bg=SIDEBAR)
        inner.pack(fill="both", expand=True, padx=14, pady=(22, 16))

        brand = tk.Frame(inner, bg=SIDEBAR)
        brand.pack(fill="x", padx=4)
        try:
            icon_image = tk.PhotoImage(file=str(PROJECT_DIR / "assets" / "icon-256.png"))
            # 256x256 -> ~42x42
            icon_image = icon_image.subsample(6, 6)
            self._sidebar_icon = icon_image
            logo = tk.Label(brand, image=icon_image, bg=SIDEBAR, bd=0)
            logo.pack(side="left")
        except Exception:
            logo = tk.Canvas(brand, width=42, height=42, bg=SIDEBAR, highlightthickness=0, bd=0)
            logo.pack(side="left")
            rounded_rect(logo, 0, 0, 42, 42, 13, fill=ACCENT, outline="")
        brand_text = tk.Frame(brand, bg=SIDEBAR)
        brand_text.pack(side="left", padx=(11, 0), fill="x", expand=True)
        tk.Label(brand_text, text=APP_NAME, bg=SIDEBAR, fg=TEXT, font=font(14, "bold"), anchor="w", wraplength=170).pack(fill="x")
        tk.Label(brand_text, text=t("app.subtitle"), bg=SIDEBAR, fg=MUTED, font=font(8), anchor="w", wraplength=170).pack(fill="x")

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(20, 16), padx=4)
        tk.Label(
            inner,
            text=t("sidebar.menu"),
            bg=SIDEBAR,
            fg=theme.SIDEBAR_MUTED,
            font=font(7, "bold"),
            anchor="w",
        ).pack(fill="x", padx=6, pady=(0, 8))

        self.nav_rows: dict[str, dict] = {}
        for key, label, symbol in NAV_ITEMS:
            row = tk.Frame(inner, bg=SIDEBAR, cursor="hand2")
            row.pack(fill="x", pady=(0, 4))
            accent = tk.Frame(row, bg=SIDEBAR, width=3)
            accent.pack(side="left", fill="y")
            accent.pack_propagate(False)
            content = tk.Frame(row, bg=SIDEBAR, cursor="hand2")
            content.pack(side="left", fill="x", expand=True, padx=(11, 0), pady=9)

            icon = tk.Label(content, text=symbol, bg=SIDEBAR, fg=MUTED, font=font(13), width=2, anchor="w")
            icon.pack(side="left")
            text = tk.Label(content, text=label, bg=SIDEBAR, fg=TEXT_DIM, font=font(10), anchor="w")
            text.pack(side="left", fill="x", expand=True, padx=(5, 0))
            badge = tk.Label(
                content,
                text="",
                bg=CARD_ALT,
                fg=TEXT_DIM,
                font=font(8, "bold"),
                padx=6,
                pady=1,
            )
            badge.pack(side="right", padx=(6, 8))

            self.nav_rows[key] = {
                "row": row,
                "accent": accent,
                "content": content,
                "icon": icon,
                "text": text,
                "badge": badge,
            }
            for widget in (row, accent, content, icon, text, badge):
                widget.bind("<Button-1>", lambda _event, k=key: self.show_page(k))
                widget.bind("<Enter>", lambda _event, k=key: self._nav_hover(k, True))
                widget.bind("<Leave>", lambda _event, k=key: self._nav_hover(k, False))

        tk.Frame(inner, bg=SIDEBAR).pack(fill="both", expand=True)

        api_card = tk.Frame(
            inner,
            bg=BG_SOFT,
            highlightthickness=1,
            highlightbackground=BORDER,
            cursor="hand2",
        )
        api_card.pack(fill="x", pady=(0, 12))
        api_inner = tk.Frame(api_card, bg=BG_SOFT, cursor="hand2")
        api_inner.pack(fill="x", padx=11, pady=9)
        dot_row = tk.Frame(api_inner, bg=BG_SOFT, cursor="hand2")
        dot_row.pack(fill="x")
        self.api_dot = tk.Canvas(dot_row, width=9, height=9, bg=BG_SOFT, highlightthickness=0, bd=0)
        self.api_dot.pack(side="left", pady=(3, 0))
        self.api_dot.create_oval(0, 0, 8, 8, fill=GREEN, outline="")
        self.api_label = tk.Label(
            dot_row,
            text=t("bridge.title"),
            bg=BG_SOFT,
            fg=TEXT_DIM,
            font=font(9, "bold"),
            anchor="w",
        )
        self.api_label.pack(side="left", padx=(7, 0))
        self.api_status_label = tk.Label(
            api_inner,
            text=t("bridge.connected"),
            bg=BG_SOFT,
            fg=GREEN,
            font=font(9, "bold"),
            anchor="w",
        )
        self.api_status_label.pack(fill="x", pady=(3, 0))
        self.api_hint_label = tk.Label(
            api_inner,
            text=t("bridge.help"),
            bg=BG_SOFT,
            fg=MUTED,
            font=font(8),
            anchor="w",
        )
        self.api_hint_label.pack(fill="x", pady=(2, 0))

        for widget in (api_card, api_inner, dot_row, self.api_dot, self.api_label, self.api_status_label, self.api_hint_label):
            widget.bind("<Button-1>", lambda _event: self.show_page("extension"))

        tk.Label(
            inner,
            text=f"v{VERSION}  ·  Linux",
            bg=SIDEBAR,
            fg=theme.SIDEBAR_MUTED,
            font=font(8),
            anchor="center",
        ).pack(fill="x")

    # ------------------------------------------------------------------ olaylar
    def _bind_events(self) -> None:
        self.bind_all("<Button-4>", self._on_mousewheel)
        self.bind_all("<Button-5>", self._on_mousewheel)
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.bind("<Control-n>", lambda _event: self._focus_url())
        self.bind("<Control-l>", lambda _event: self._focus_url())
        self.bind("<Control-o>", lambda _event: self.open_download_folder())
        self.bind("<Control-q>", lambda _event: self.quit_app())
        self.bind("<F5>", lambda _event: self.refresh_now())

    def _on_mousewheel(self, event):
        widget = getattr(event, "widget", None)
        while widget is not None:
            if isinstance(widget, ScrollFrame):
                if getattr(event, "num", None) == 4:
                    units = -3
                elif getattr(event, "num", None) == 5:
                    units = 3
                else:
                    units = -3 if getattr(event, "delta", 0) > 0 else 3
                widget.scroll_by(units)
                return "break"
            widget = getattr(widget, "master", None)
        return None

    def _focus_url(self) -> None:
        self.show_page("downloads")
        self.pages["downloads"].focus_url()

    def open_download_folder(self) -> None:
        try:
            open_in_file_manager(self.cfg.download_dir)
        except Exception as exc:
            self.toast(t("toast.folder_open_failed", error=exc), "error")

    def _start_tray(self) -> None:
        if self._tray_icon is not None:
            return

        def action_show():
            self.post(self._show_from_tray)

        def action_open_folder():
            self.post(self.open_download_folder)

        def action_pause_all():
            try:
                self.manager.pause_all()
            except Exception:
                log.exception("Tepsi: tümünü duraklatma başarısız")
            self.post(self.refresh_now)

        def action_resume_all():
            try:
                self.manager.resume_all()
            except Exception:
                log.exception("Tepsi: tümünü sürdürme başarısız")
            self.post(self.refresh_now)

        def action_quit():
            self._force_quit = True
            self.post(self.on_close)

        actions = {
            "show": action_show,
            "open_folder": action_open_folder,
            "pause_all": action_pause_all,
            "resume_all": action_resume_all,
            "quit": action_quit,
        }
        menu_items = [
            ("show", t("tray.show")),
            ("open_folder", t("tray.open_folder")),
            None,
            ("pause_all", t("tray.pause_all")),
            ("resume_all", t("tray.resume_all")),
            None,
            ("quit", t("tray.quit")),
        ]
        icon_path = PROJECT_DIR / "assets" / "icon.png"

        # 1) Yerel StatusNotifierItem: masaüstü paneliyle doğrudan D-Bus
        # üzerinden konuşur; KDE Plasma ve GNOME'da menülü çalışır.
        if native_tray_available():
            tray = None
            try:
                tray = NativeSystemTray(
                    APP_NAME,
                    icon_path,
                    menu_items,
                    actions,
                    subtitle=t("app.subtitle"),
                )
                tray.start()
                self._tray_icon = tray
                self._tray_backend = tray.backend_name
                self._tray_has_menu = tray.has_menu
                log.info("Sistem tepsisi başlatıldı (%s)", self._tray_backend)
                return
            except Exception as exc:
                log.info("StatusNotifierItem kullanılamadı, pystray denenecek: %s", exc)
                if tray is not None:
                    try:
                        tray.stop()
                    except Exception:
                        pass

        # 2) pystray yedeği (AppIndicator, Gtk.StatusIcon veya XEmbed).
        if not TRAY_AVAILABLE:
            return
        try:
            image = PILImage.open(icon_path)

            def on_show(icon, item):
                action_show()

            def on_open_folder(icon, item):
                action_open_folder()

            def on_pause_all(icon, item):
                action_pause_all()

            def on_resume_all(icon, item):
                action_resume_all()

            def on_quit(icon, item):
                action_quit()

            menu = pystray.Menu(
                pystray.MenuItem(t("tray.show"), on_show, default=True),
                pystray.MenuItem(t("tray.open_folder"), on_open_folder),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(t("tray.pause_all"), on_pause_all),
                pystray.MenuItem(t("tray.resume_all"), on_resume_all),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(t("tray.quit"), on_quit),
            )
            icon = pystray.Icon("AbrekDownload", image, APP_NAME, menu)
            self._tray_icon = icon
            self._tray_backend = _pystray_backend_name(pystray)
            self._tray_has_menu = _pystray_has_menu(pystray)
            threading.Thread(target=icon.run, daemon=True).start()
            log.info(
                "Sistem tepsisi başlatıldı (%s, menü=%s)",
                self._tray_backend,
                self._tray_has_menu,
            )
        except Exception:
            self._tray_icon = None
            self._tray_backend = ""
            self._tray_has_menu = False
            log.exception("Sistem tepsisi başlatılamadı")

    def _show_from_tray(self) -> None:
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def _notify_background_running(self) -> None:
        if self._tray_hint_shown:
            return
        self._tray_hint_shown = True
        if not shutil.which("notify-send"):
            return
        try:
            subprocess.Popen(
                [
                    "notify-send",
                    "-a",
                    APP_NAME,
                    APP_NAME,
                    t("tray.background_running"),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            log.debug("Tepsi bildirimi gönderilemedi", exc_info=True)

    def _maybe_show_welcome(self) -> None:
        if self._closing:
            return
        if bool(self.cfg.get("onboarded", False)):
            return
        try:
            WelcomeDialog(self, self)
        except Exception:
            log.exception("Karşılama penceresi açılamadı")

    def show_help(self) -> None:
        try:
            show_quick_guide(self, self)
        except Exception:
            log.exception("Yardım penceresi açılamadı")

    def _stop_tray(self) -> None:
        icon = self._tray_icon
        self._tray_icon = None
        self._tray_backend = ""
        self._tray_has_menu = False
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    # ------------------------------------------------------------------ gezinme
    def show_page(self, key: str) -> None:
        if key not in self.pages:
            return
        self._active_page = key
        self.pages[key].tkraise()
        title, subtitle = PAGE_META[key]
        self.page_title.configure(text=title)
        self.page_subtitle.configure(text=subtitle)
        self._paint_nav()
        page = self.pages[key]
        on_show = getattr(page, "on_show", None)
        if callable(on_show):
            try:
                on_show()
            except Exception:
                log.exception("Sayfa hazırlanamadı: %s", key)
        if key == "extension":
            self.pages["extension"].refresh_status(self.server is not None, self.server_error)
        self.refresh_now()

    def _paint_nav(self) -> None:
        for key, widgets in self.nav_rows.items():
            active = key == self._active_page
            bg = theme.SIDEBAR_ACTIVE if active else SIDEBAR
            for name in ("row", "content", "icon", "text", "badge"):
                widgets[name].configure(bg=bg)
            widgets["accent"].configure(bg=ACCENT if active else SIDEBAR)
            widgets["icon"].configure(fg=ACCENT if active else MUTED)
            widgets["text"].configure(
                fg=TEXT if active else TEXT_DIM,
                font=font(10, "bold" if active else "normal"),
            )
            count = self._nav_counts.get(key, 0)
            badge = widgets["badge"]
            if count:
                badge.configure(
                    text=str(count),
                    bg=ACCENT if active else CARD_ALT,
                    fg="#0b1020" if active else TEXT_DIM,
                )
                if not badge.winfo_manager():
                    badge.pack(side="right", padx=(6, 8))
            else:
                if badge.winfo_manager():
                    badge.pack_forget()

    def _nav_hover(self, key: str, entering: bool) -> None:
        if key == self._active_page:
            return
        bg = theme.SIDEBAR_HOVER if entering else SIDEBAR
        widgets = self.nav_rows[key]
        for name in ("row", "content", "icon", "text", "badge"):
            widgets[name].configure(bg=bg)

    # ------------------------------------------------------------------ durum
    def _poll(self) -> None:
        if self._closing:
            return
        try:
            snapshot = self.manager.snapshot()
        except Exception:
            log.exception("Durum alınamadı")
        else:
            self._last_snapshot = snapshot
            self._apply_snapshot(snapshot)
        self.after(700, self._poll)

    def _poll_clipboard(self) -> None:
        if self._closing:
            return
        if bool(self.cfg.get("watch_clipboard", False)):
            try:
                text = self.clipboard_get().strip()
                if text and text != self._last_clipboard:
                    # Aynı video bağlantısı panoya tekrar geldiğinde de
                    # algılanabilmesi için son içeriği her durumda güncelle.
                    self._last_clipboard = text
                    # yt-dlp birçok siteyi desteklediği için sabit bir alan
                    # listesiyle sınırlamak yerine tüm http(s) bağlantılarını
                    # aday olarak kabul et. Bu özellik isteğe bağlıdır.
                    if is_http_url(text):
                        self.pages["downloads"].url_entry.set_value(text)
                        self.show_page("downloads")
                        self.toast(t("clipboard.detected_toast"), "info")
            except Exception:
                pass
        self.after(2000, self._poll_clipboard)

    def refresh_now(self) -> None:
        if self._closing:
            return
        try:
            snapshot = self.manager.snapshot()
        except Exception:
            log.exception("Durum yenilenemedi")
            return
        self._last_snapshot = snapshot
        self._apply_snapshot(snapshot)

    def _apply_snapshot(self, snapshot: dict) -> None:
        page = self.pages.get(self._active_page)
        if page is not None and hasattr(page, "update_snapshot"):
            try:
                page.update_snapshot(snapshot)
            except Exception:
                log.exception("Sayfa güncellenemedi: %s", self._active_page)

        tasks = snapshot.get("tasks") or []
        active = int(snapshot.get("active") or 0)
        queued = int(snapshot.get("queued") or 0)
        speed = float(snapshot.get("speed") or 0.0)
        errors = int(snapshot.get("errors") or 0)
        parts = [t("stats.active", count=active)]
        if queued:
            parts.append(t("stats.queued", count=queued))
        if speed:
            parts.append(human_speed(speed))
        if errors:
            parts.append(t("stats.errors", count=errors))
        if snapshot.get("capture_paused"):
            parts.append(t("stats.capture_paused"))
        self.stats_label.configure(text="●  " + "   ·   ".join(parts))

        active_tasks = sum(1 for task in tasks if task.get("status") not in {"completed", "canceled", "error"})
        self._nav_counts["downloads"] = active_tasks
        self._nav_counts["captures"] = int(snapshot.get("capture_count") or 0)
        self._paint_nav()
        self._maybe_notify(snapshot)
        self._maybe_notify_downloads(tasks)

    def _maybe_notify(self, snapshot: dict) -> None:
        count = int(snapshot.get("capture_count") or 0)
        previous = self._last_capture_count
        self._last_capture_count = count
        if previous is None or count <= previous:
            return
        if not self.cfg.get("notify_captures", True):
            return
        if not shutil.which("notify-send"):
            return
        captures = snapshot.get("captures") or []
        title = t("notify.new_capture")
        if captures:
            title = str(captures[0].get("display_title") or title)[:140]
        try:
            subprocess.Popen(
                ["notify-send", "-a", APP_NAME, t("notify.new_capture"), title],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            log.debug("Bildirim gönderilemedi", exc_info=True)

    def _maybe_notify_downloads(self, tasks: list[dict]) -> None:
        if not self.cfg.get("notify_downloads", True):
            return
        if not shutil.which("notify-send"):
            return
        completed_ids: set[str] = set()
        failed_ids: set[str] = set()
        for task in tasks:
            task_id = str(task.get("id") or "")
            if not task_id:
                continue
            status = task.get("status")
            if status == "completed":
                completed_ids.add(task_id)
                if task_id in self._notified_completed:
                    continue
                self._notified_completed.add(task_id)
                title = str(task.get("display_title") or task.get("title") or t("details.default_title"))[:140]
                filepath = str(task.get("filepath") or "")
                body = filepath or t("notify.download_complete")
                try:
                    subprocess.Popen(
                        ["notify-send", "-a", APP_NAME, t("notify.download_complete"), f"{title}\n{body}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    log.debug("İndirme bildirimi gönderilemedi", exc_info=True)
                if self.cfg.get("notify_sound", True):
                    try:
                        sound = "/usr/share/sounds/freedesktop/stereo/complete.oga"
                        import os as _os
                        if not _os.path.exists(sound):
                            sound = "/usr/share/sounds/freedesktop/stereo/message.oga"
                        for player in ("paplay", "pw-play", "aplay"):
                            if shutil.which(player):
                                subprocess.Popen(
                                    [player, sound],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                )
                                break
                    except Exception:
                        log.debug("Ses bildirimi gönderilemedi", exc_info=True)
            elif status == "error":
                failed_ids.add(task_id)
                if task_id in self._notified_failed:
                    continue
                self._notified_failed.add(task_id)
                title = str(task.get("display_title") or task.get("title") or t("details.default_title"))[:140]
                reason = str(task.get("error") or task.get("detail") or t("task.status.error"))[:220]
                try:
                    subprocess.Popen(
                        ["notify-send", "-a", APP_NAME, t("notify.download_failed"), f"{title}\n{reason}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    log.debug("Hata bildirimi gönderilemedi", exc_info=True)
        # Yeniden denenen görevler tekrar bildirilebilsin diye kümeleri güncelle.
        self._notified_completed &= completed_ids
        self._notified_failed &= failed_ids

    # ------------------------------------------------------------------ köprü
    def _paint_api_status(self, ok: bool) -> None:
        self.api_dot.delete("all")
        self.api_dot.create_oval(0, 0, 8, 8, fill=GREEN if ok else RED, outline="")
        self.api_label.configure(text=t("bridge.title"))
        self.api_status_label.configure(
            text=t("bridge.connected") if ok else t("bridge.disconnected"),
            fg=GREEN if ok else RED,
        )

    def _update_banner(self) -> None:
        if self.server_error:
            self.banner_label.configure(
                text=t("bridge.banner_error", error=self.server_error)
            )
            self.banner.pack(fill="x", padx=26, pady=(12, 0), before=self.content)
        else:
            self.banner.pack_forget()

    def retry_server(self) -> None:
        if self.server is not None:
            self.toast(t("toast.bridge_running"), "info")
            return
        try:
            server = ApiServer(self.manager)
            server.start()
        except OSError as exc:
            self.server_error = str(exc)
            self._update_banner()
            self.toast(t("toast.bridge_still_down", error=exc), "error")
            return
        except Exception as exc:
            self.server_error = str(exc)
            self._update_banner()
            self.toast(t("toast.bridge_failed", error=exc), "error")
            return
        self.server = server
        self.server_error = ""
        self._update_banner()
        self._paint_api_status(True)
        self.pages["extension"].refresh_status(True)
        self.toast(t("toast.bridge_restarted"), "success")

    # ------------------------------------------------------------------ görevler
    def pause_task(self, task_id: str) -> None:
        self.manager.pause_task(task_id)
        self.refresh_now()

    def resume_task(self, task_id: str) -> None:
        self.manager.resume_task(task_id)
        self.refresh_now()

    def cancel_task(self, task_id: str) -> None:
        self.manager.cancel_task(task_id)
        self.refresh_now()

    def retry_task(self, task_id: str) -> None:
        self.manager.retry_task(task_id)
        self.refresh_now()

    def queue_url(self, url: str) -> None:
        """Komut satırından gelen bağlantıyı kuyruğa ekler."""
        self.show_page("downloads")
        quality = str(self.cfg.get("default_quality", "best") or "best")
        try:
            task, duplicate = self.manager.add_url(url, quality=quality)
        except Exception as exc:
            self.pages["downloads"].url_entry.set_value(url)
            self.toast(t("downloads.toast.add_failed", error=exc), "error")
            return
        if duplicate:
            self.toast(t("downloads.toast.already_queued"), "warning")
        else:
            self.toast(t("downloads.toast.queued", title=task.display_title()), "success")
        self.refresh_now()

    def redownload_task(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        if task is None:
            self.toast(t("toast.task_not_found"), "warning")
            return
        try:
            new_task, duplicate = self.manager.add_url(
                task.url,
                quality=task.quality,
                kind=task.kind or "auto",
                title=task.title,
                page_url=task.page_url,
                referer=task.referer,
            )
        except Exception as exc:
            self.toast(t("toast.redownload_failed", error=exc), "error")
            return
        if duplicate:
            self.toast(t("toast.already_in_queue"), "warning")
        else:
            self.toast(t("toast.capture_download_started", title=new_task.display_title()), "success")
        self.refresh_now()

    def remove_task(self, task_id: str) -> None:
        if not self.manager.remove_task(task_id):
            self.toast(t("toast.active_remove"), "warning")
            return
        self.refresh_now()

    def open_task_file(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        if task is None or not task.filepath:
            self.toast(t("toast.file_not_found"), "warning")
            return
        if not Path(task.filepath).exists():
            self.toast(t("toast.file_missing"), "error")
            return
        try:
            open_path(task.filepath)
        except Exception as exc:
            self.toast(t("toast.file_open_failed", error=exc), "error")

    def open_task_folder(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        target = task.filepath if task is not None and task.filepath else str(self.cfg.download_dir)
        try:
            open_in_file_manager(target)
        except Exception as exc:
            self.toast(t("toast.folder_open_failed", error=exc), "error")

    def extract_audio(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        if task is None or not task.filepath or not Path(task.filepath).exists():
            self.toast(t("toast.file_missing_warn"), "warning")
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.toast(t("toast.audio_no_ffmpeg"), "error")
            return
        src = Path(task.filepath)
        dst = src.with_suffix(".mp3")
        if dst.exists():
            self.toast(t("toast.audio_exists"), "info")
            return
        self.toast(t("toast.audio_extracting"), "info")

        def worker():
            try:
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(src), "-vn", "-acodec", "libmp3lame", "-q:a", "2", str(dst)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                self.post(lambda: self.toast(t("toast.audio_done", name=dst.name), "success"))
            except Exception as exc:
                self.post(lambda error=str(exc): self.toast(t("toast.audio_failed", error=error), "error"))

        threading.Thread(target=worker, daemon=True).start()

    def move_task(self, task_id: str, direction: int) -> None:
        if self.manager.move_task(task_id, direction):
            self.refresh_now()

    def set_priority(self, task_id: str, priority: str) -> None:
        if self.manager.set_priority(task_id, priority):
            self.refresh_now()

    def show_task_details(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        if task is None:
            return
        show_details_dialog(self, task.snapshot())

    def diagnose_task(self, task_id: str) -> None:
        task = self.manager.get_task(task_id)
        if task is None:
            return
        show_details_dialog(self, task.snapshot())

    # ------------------------------------------------------------------ yakalananlar
    def download_capture(self, capture_id: str) -> None:
        # Ses/görüntü eşleştirmesi yt-dlp probe'u çalıştırabilir; arayüzün
        # donmaması için kuyruğa ekleme işlemini arka planda yap.
        def worker() -> None:
            try:
                task, duplicate = self.manager.download_capture(capture_id)
            except ValueError as exc:
                message = str(exc)
                self.post(lambda: self.toast(message, "error"))
                return
            except Exception as exc:
                message = t("toast.download_failed", error=exc)
                self.post(lambda: self.toast(message, "error"))
                return
            title = task.display_title()
            self.post(lambda: self._capture_queued(title, duplicate))

        threading.Thread(target=worker, daemon=True).start()

    def _capture_queued(self, title: str, duplicate: bool) -> None:
        if duplicate:
            self.toast(t("toast.already_queued"), "warning")
        else:
            self.toast(t("toast.download_started", title=title), "success")
        self.show_page("downloads")

    def remove_capture(self, capture_id: str) -> None:
        self.manager.remove_capture(capture_id)
        self.refresh_now()

    # ------------------------------------------------------------------ bildirim
    def toast(self, text: str, kind: str = "info") -> None:
        palette = {
            "success": (theme.GREEN_SOFT, theme.GREEN, BORDER_LIGHT),
            "error": (RED_SOFT, RED, BORDER_LIGHT),
            "warning": (theme.YELLOW_SOFT, YELLOW, BORDER_LIGHT),
            "info": (CARD_ALT, TEXT, BORDER_LIGHT),
        }
        bg, fg, border = palette.get(kind, palette["info"])
        self.toast_label.configure(text=text, bg=bg, fg=fg, highlightbackground=border)
        self.toast_label.place(relx=1.0, rely=1.0, x=-24, y=-64, anchor="se")
        self.toast_label.lift()
        if self._toast_after is not None:
            try:
                self.after_cancel(self._toast_after)
            except tk.TclError:
                pass
        self._toast_after = self.after(3800, self._hide_toast)

    def _hide_toast(self) -> None:
        self._toast_after = None
        try:
            self.toast_label.place_forget()
        except tk.TclError:
            pass

    def post(self, callback) -> None:
        self._queue.put(callback)

    def _drain_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                callback = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                log.exception("Arka plan geri çağrısı başarısız")
        self.after(120, self._drain_queue)

    # ------------------------------------------------------------------ kapatma
    def quit_app(self) -> None:
        """Sistem tepsisine gizlenmeden uygulamayı tamamen kapat."""
        self._force_quit = True
        self.on_close()

    def on_close(self) -> None:
        if self._closing:
            return
        if should_hide_to_tray(
            force_quit=self._force_quit,
            tray_icon=self._tray_icon,
            tray_has_menu=self._tray_has_menu,
            close_to_tray=bool(self.cfg.get("close_to_tray", False)),
        ):
            # Pencere gizlenir; indirmeler ve yerel köprü arka planda çalışmaya
            # devam eder. Tepsideki "Çıkış" veya Ctrl+Q gerçekten kapatır.
            try:
                self.withdraw()
            except tk.TclError:
                pass
            else:
                self._notify_background_running()
                return
        self._closing = True
        self.title(t("app.closing"))
        try:
            self.cfg.set("window_geometry", self.geometry())
            self.cfg.save()
        except Exception:
            log.exception("Pencere geometrisi kaydedilemedi")
        self.update_idletasks()
        try:
            self.manager.shutdown(timeout=5.0)
        except Exception:
            log.exception("İndirme yöneticisi kapatılamadı")
        if self.server is not None:
            try:
                self.server.stop()
            except Exception:
                log.exception("API sunucusu kapatılamadı")
            self.server = None
        self._closed_cleanly = True
        self._stop_tray()
        try:
            self.destroy()
        except tk.TclError:
            pass


def acquire_instance_lock():
    lock_path = STATE_DIR / "app.lock"
    try:
        handle = lock_path.open("w", encoding="utf-8")
    except OSError:
        log.exception("Kilit dosyası açılamadı")
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def queue_url_via_api(url: str) -> bool:
    """Çalışan uygulamaya bağlantıyı yerel API üzerinden gönderir.

    Yapılandırılmış bir erişim tokeni varsa ``X-Abrek-Token`` başlığıyla
    gönderilir; böylece token korumalı yeni kurulumlarda ikinci örnek
    bağlantıyı kuyruğa ekleyebilir.
    """
    import urllib.request

    try:
        token = str(Config().get("api_token", "") or "").strip()
    except Exception:
        token = ""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Abrek-Token"] = token
    payload = json.dumps({"url": url}).encode("utf-8")
    request = urllib.request.Request(
        f"http://{API_HOST}:{API_PORT}/api/download",
        data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2.0) as response:
            if not 200 <= response.status < 300:
                return False
            data = json.loads(response.read().decode("utf-8"))
            return bool(data.get("ok"))
    except Exception:
        return False


def show_already_running() -> None:
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            APP_NAME,
            t("app.already_running"),
            parent=root,
        )
        root.destroy()
    except Exception:
        print(t("app.already_running_stderr"), file=sys.stderr)


def handle_cli_flags(argv: list[str]) -> int | None:
    """--help / --version isteklerini uygulamayı açmadan yanıtlar."""
    args = [str(arg).strip() for arg in argv]
    if any(arg in {"-h", "--help"} for arg in args):
        print(t("cli.help", version=VERSION))
        return 0
    if any(arg in {"-V", "--version"} for arg in args):
        print(t("cli.version", version=VERSION))
        return 0
    return None


def main() -> int:
    cli_result = handle_cli_flags(sys.argv[1:])
    if cli_result is not None:
        return cli_result
    setup_logging()
    log.info("Abrek Download starting (version %s)", VERSION)
    url_argument = first_url_argument(sys.argv[1:])

    lock = acquire_instance_lock()
    if lock is False:
        if url_argument and queue_url_via_api(url_argument):
            print(t("cli.url_queued"))
            return 0
        show_already_running()
        return 0
    if lock is None:
        return 1

    config = Config()
    try:
        config.ensure_api_token()
    except Exception:
        log.exception("Erişim anahtarı doğrulanamadı")
    manager = DownloadManager(config)
    server: ApiServer | None = None
    server_error = ""
    try:
        server = ApiServer(manager)
        server.start()
    except OSError as exc:
        server_error = str(exc)
        log.error("Yerel API başlatılamadı: %s", exc)
    except Exception as exc:
        server_error = str(exc)
        log.exception("Yerel API başlatılırken beklenmeyen hata")

    app: VideoAvciApp | None = None
    exit_code = 0
    try:
        app = VideoAvciApp(config, manager, server, server_error)
        if url_argument:
            app.after(250, lambda: app.queue_url(url_argument))
        app.mainloop()
    except Exception:
        log.exception("Uygulama çöktü")
        exit_code = 1
        try:
            if app is not None:
                app.destroy()
        except Exception:
            pass
    finally:
        if app is None or not getattr(app, "_closed_cleanly", False):
            try:
                manager.shutdown(timeout=4.0)
            except Exception:
                log.exception("Kapanış temizliği başarısız")
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            lock.close()
        except Exception:
            pass
        log.info("Abrek Download kapandı")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
